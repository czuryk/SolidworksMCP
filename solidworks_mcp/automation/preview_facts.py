"""What mode='preview' shows of the bodies it built: the faces of every body and
pictures. The preview part has no file, so the pictures are painted from its tessellation (mesh_painter), not taken from the
SolidWorks window.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)
PICTURE_PX = 800
VIEWS = ('isometric', 'front')


def face_counts(bodies):
    """{body name: number of faces}."""
    from .com_utils import com_get
    counts = {}
    for name, body in bodies.items():
        try:
            counts[name] = int(com_get(body, 'GetFaceCount'))
        except Exception:
            continue
    return counts


def pictures(meshes, directory, views=VIEWS, width=PICTURE_PX):
    """[{view, path, sha256, size_px}] of {body name: triangles in mm}, every body its own colour."""
    import hashlib
    import numpy as np
    from ..mesh_painter import fitted, paint
    from ..reference_probe import PALETTE, VIEW_DIRECTIONS
    names = sorted(meshes)
    if not names:
        return []
    colours = {name: PALETTE[index % len(PALETTE)] for index, name in enumerate(names)}
    points = np.vstack([np.asarray(meshes[name], float).reshape(-1, 3) for name in names])
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    found = []
    for view in views:
        forward, up = VIEW_DIRECTIONS[view][:2]
        image, _ = paint({name: meshes[name] for name in names}, colours, fitted(points, forward, up, width), forward,
                         width)
        path = folder / f'preview_{view}.png'
        image.save(path)
        found.append({'view': view, 'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                      'size_px': list(image.size)})
    return found


def preview_pictures(bodies, directory=None):
    """The pictures of native bodies {name: IBody2}; [] when they cannot be read: a preview never fails for them."""
    from .native_mesh import body_triangles
    from .runtime import default_state_dir
    try:
        folder = Path(directory) if directory else Path(default_state_dir()) / 'previews' / uuid.uuid4().hex[:12]
        return pictures({name: body_triangles(body) for name, body in bodies.items()}, folder)
    except Exception as exc:
        logger.warning('No pictures of the preview: %s: %s', type(exc).__name__, exc)
        return []
