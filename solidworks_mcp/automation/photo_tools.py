"""The tools solve_camera, overlay_model, photo_to_model and blueprint: the arguments of a call for photo_camera and
blueprint; COM-free."""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path

import numpy as np

from ..shape_program import ProgramError
from .scene_meshes import file_of, scene_meshes

MAX_PIXELS = 2000
PICTURE_PX = (16, 100_000)     # width and height a picture may have


def _directory(directory):
    from .runtime import default_state_dir
    if directory is None:
        return Path(default_state_dir()) / 'photos' / uuid.uuid4().hex[:10]
    target = Path(str(directory))
    if not target.is_absolute():
        raise ProgramError('INVALID_PATH', 'directory must be absolute', argument='directory')
    return target


def _camera(camera, camera_path):
    from ..photo_camera import camera_of
    if (camera is None) == (camera_path is None):
        raise ProgramError('INVALID_ARGUMENT', 'give camera (the answer of solve_camera) or camera_path (the file it '
                           'saved)', argument='camera')
    if camera_path is not None:
        try:
            camera = json.loads(file_of(camera_path, 'camera_path').read_text(encoding='utf-8'))
        except ValueError:
            raise ProgramError('INVALID_CAMERA', 'camera_path is the .json solve_camera saved',
                               argument='camera_path') from None
    return camera_of(camera)


def solve_camera(points, image=None, size_px=None, kind='auto', cropped=False, lens=False, save_path=None,
                 directory=None):
    from .. import photo_camera
    if image is None and size_px is None:
        raise ProgramError('INVALID_ARGUMENT', 'give image (or size_px [width, height] of the picture)', argument='image')
    size = photo_camera.image_size(image) if image is not None else [float(v) for v in size_px]
    if len(size) != 2 or not all(PICTURE_PX[0] <= v <= PICTURE_PX[1] for v in size):
        raise ProgramError('INVALID_ARGUMENT', f'size_px is [width, height] of the picture, {PICTURE_PX[0]} to {PICTURE_PX[1]} '
                           'pixels each', argument='size_px')
    data = photo_camera.solve_camera(points, size, kind, cropped, lens)
    camera = data['camera']
    data['observe_with'] = {'name': 'photo', 'direction': camera['direction'], 'up': camera['up']}
    if save_path is not None:
        target = Path(str(save_path))
        if not target.is_absolute() or target.suffix.lower() != '.json':
            raise ProgramError('INVALID_PATH', 'save_path is an absolute .json path', argument='save_path')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(camera, indent=1), encoding='utf-8')
        data['saved'] = str(target)
    if image is not None:
        frame = photo_camera.overlay(image, photo_camera.camera_of(camera), {}, _directory(directory) / 'points.png',
                                     points=data['points'])
        data['images'] = [{'kind': 'points', **{key: frame[key] for key in ('path', 'sha256', 'size_px')},
                           'legend': 'red cross: the pixel given; green ring: where the camera sees the model point'}]
    many = len(points)
    unknown = 7 + 2 * bool(cropped) + bool(lens) if camera['kind'] == 'perspective' else 6
    if 2 * many < unknown + 4:
        data['unchecked'] = (f'{many} points fit a camera nearly whatever they are: {math.ceil(unknown / 2) + 2} or more '
                             'show an error')
    message = f"{camera['kind']} camera through {many} points, {data['rms_px']} px off on average, worst {data['max_px']}"
    if data.get('suspect'):
        message += (f"; point {data['suspect']['point']} does not belong to the rest: without it "
                    f"{data['suspect']['rms_px_without_it']} px")
    return data, message


def overlay_model(image, documents, camera=None, camera_path=None, fill=.18, width=1600, directory=None):
    from .. import photo_camera
    found = _camera(camera, camera_path)
    size = photo_camera.image_size(image)
    if 'size_px' in found and [int(v) for v in found['size_px']] != [int(v) for v in size]:
        raise ProgramError('CAMERA_OF_ANOTHER_PICTURE', f"the camera is of a picture of {found['size_px']} px, this one "
                           f'has {list(size)}', argument='image')
    meshes, missing = scene_meshes(documents, 'documents')
    frame = photo_camera.overlay(image, found, meshes, _directory(directory) / 'overlay.png', width, fill)
    data = {'images': [{'kind': 'overlay', 'path': frame['path'], 'sha256': frame['sha256'], 'size_px': frame['size_px']}],
            'colours': frame['colours'], **({'not_in_picture': frame['not_in_picture']} if frame.get('not_in_picture') else {}),
            **({'without_mesh': missing} if missing else {})}
    return data, f"{len(frame['colours'])} components drawn over {Path(str(image)).name}"


def photo_to_model(px, camera=None, camera_path=None, plane=None, documents=None):
    from .. import photo_camera
    found = _camera(camera, camera_path)
    try:
        pixels = np.array([[float(v) for v in item] for item in px])
        assert pixels.ndim == 2 and pixels.shape[1] == 2 and 1 <= len(pixels) <= MAX_PIXELS and np.isfinite(pixels).all()
    except (TypeError, ValueError, AssertionError):
        raise ProgramError('INVALID_ARGUMENT', f'px is a list of up to {MAX_PIXELS} pixels [u, v]', argument='px') from None
    if (plane is None) == (documents is None):
        raise ProgramError('INVALID_ARGUMENT', 'a pixel is a line of sight: give plane {origin, normal, x_dir} to meet it, or '
                           'documents for the first surface it meets', argument='plane')
    points, data = [], {}
    if plane is not None:
        try:
            origin, normal = (np.array([float(v) for v in plane[key]]) for key in ('origin', 'normal'))
            across = np.array([float(v) for v in plane['x_dir']]) if plane.get('x_dir') is not None else None
            assert origin.shape == normal.shape == (3,) and (across is None or across.shape == (3,))
        except (KeyError, TypeError, ValueError, AssertionError):
            raise ProgramError('INVALID_PLANE', 'plane is {origin: [x, y, z], normal: [x, y, z], x_dir: [x, y, z]}',
                               argument='plane') from None
        places = photo_camera.on_plane(found, pixels, origin, normal)
        if across is not None:
            normal = normal / np.linalg.norm(normal)
            across = across - normal * float(across @ normal)
            if np.linalg.norm(across) < 1e-9:
                raise ProgramError('INVALID_PLANE', 'x_dir runs along the normal of the plane', argument='plane')
            across = across / np.linalg.norm(across)
            over = np.cross(normal, across)
        for at, place in zip(pixels, places):
            item = {'px': [round(float(v), 2) for v in at],
                    'model': None if place is None else [round(float(v), 3) for v in place]}
            if place is not None and across is not None:
                item['on_plane'] = [round(float((place - origin) @ way), 3) for way in (across, over)]
            points.append(item)
    else:
        meshes, missing = scene_meshes(documents, 'documents')
        if missing:
            data['without_mesh'] = missing
        for at, met in zip(pixels, photo_camera.on_meshes(found, pixels, meshes)):
            points.append({'px': [round(float(v), 2) for v in at], 'model': None} if met is None else
                          {'px': [round(float(v), 2) for v in at], 'component': met[0],
                           'model': [round(float(v), 3) for v in met[1]],
                           'normal': [round(float(v), 5) for v in met[2]]})
    met = sum(item['model'] is not None for item in points)
    data['points'] = points
    where = 'the plane' if plane is not None else 'the model'
    return data, f'{met} of {len(points)} pixels meet {where}'


def blueprint(name, image=None, view=None, points=None, fit='auto', window=None, documents=None, max_gap_mm=1.,
              min_length_mm=2., refine=False, width=1600, directory=None):
    from .. import blueprint as drawings
    meshes, missing = (None, []) if documents is None else scene_meshes(documents, 'documents')
    data, message = drawings.blueprint(name, image, view, points, fit, window, meshes, max_gap_mm, min_length_mm, refine,
                                       width, None if directory is None else str(_directory(directory)))
    if missing:
        data['without_mesh'] = missing
    return data, message
