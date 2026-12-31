"""Names beside a picture with a line to what they name; COM-free.

Which part a pixel shows is read from the triangles of the parts, not from the picture: two white parts look the same.
The line of a label ends deep inside the visible region of its part, and the texts stand in columns beside the picture,
so they cover neither the model nor each other.
"""

from __future__ import annotations

import math

import numpy as np

GRID = 480                      # cells of the longer side of the map of owners
MIN_CELLS = 6                   # a region with fewer cells is no place for a line


def owner_map(meshes, mapping, forward, size, clip=None):
    """(owner, scale): the index of the mesh each cell of a picture of size (width, height) shows, -1 for none, and the
    cells per pixel. mapping and forward: how the picture shows the model (see mesh_painter.projector); clip: what a
    section leaves."""
    from .mesh_painter import front_triangles, inside_first, projector
    scale = min(1., GRID / max(size))
    meshes = [np.asarray(triangles, float).reshape(-1, 3, 3) for triangles in meshes]
    starts = np.cumsum([0] + [len(triangles) for triangles in meshes])
    every = np.concatenate(meshes) if meshes else np.zeros((0, 3, 3))
    front = front_triangles(every, projector(mapping, forward), size, scale, clip,
                            None if clip is None else inside_first(every, forward, mapping['px_per_mm']))
    owner = np.full(front.shape, -1, np.int64)
    owner[front >= 0] = np.searchsorted(starts, front[front >= 0], side='right') - 1
    return owner, scale


def anchors(owner, scale, count):
    """{mesh index: (x, y) px} of the place deepest inside the largest visible region of each mesh."""
    from scipy import ndimage
    found = {}
    for index in range(count):
        mask = owner == index
        if mask.sum() < MIN_CELLS:
            continue
        labels, regions = ndimage.label(ndimage.binary_closing(np.pad(mask, 1), iterations=1))
        if not regions:
            continue
        sizes = ndimage.sum_labels(np.ones_like(labels), labels, range(1, regions + 1))
        region = labels == 1 + int(np.argmax(sizes))
        inside = ndimage.distance_transform_edt(region)[1:-1, 1:-1]
        inside = np.where(mask, inside, 0.)             # the closing may have bridged a gap that shows another part
        row, col = np.unravel_index(int(np.argmax(inside)), inside.shape)
        found[index] = ((col + .5) / scale, (row + .5) / scale)
    return found


def lay_out(points, width, height, line):
    """{key: ('left' | 'right', y)} of the texts for points {key: (x, y)}: beside the nearer edge, at the height of what
    they name where that is free, at least line px apart. A column takes no more texts than the picture is high."""
    room = max(1, int(height // line))
    order = sorted(points, key=lambda key: points[key][0])
    left = [key for key in order if points[key][0] < width / 2.]
    right = [key for key in order if points[key][0] >= width / 2.]
    while len(left) > room and len(right) < room:
        right.insert(0, left.pop())
    while len(right) > room and len(left) < room:
        left.append(right.pop(0))
    placed = {}
    for side, keys in (('left', left), ('right', right)):
        keys = sorted(keys, key=lambda key: points[key][1])
        step = min(line, height / max(1, len(keys)))
        ys = []
        for key in keys:
            ys.append(max(points[key][1], step / 2. if not ys else ys[-1] + step))
        limit = height - step / 2.
        for index in range(len(ys) - 1, -1, -1):
            ys[index] = min(ys[index], limit)
            limit = ys[index] - step
        placed.update({key: (side, y) for key, y in zip(keys, ys)})
    return placed


def font_of(size):
    """A font that has Cyrillic letters, or the one of PIL."""
    from PIL import ImageFont
    for name in ('segoeui.ttf', 'arial.ttf', 'DejaVuSans.ttf'):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def write_labels(image, points, texts):
    """(picture with the texts beside it, px added on the left): points {key: (x, y)} in image, texts {key: text}."""
    from PIL import Image, ImageDraw
    if not points:
        return image, 0
    size = max(13, round(max(image.size) / 55))
    font, line = font_of(size), size * 1.5
    placed = lay_out(points, image.width, image.height, line)
    widths = {key: font.getlength(texts[key]) for key in points}
    pad = size
    column = {side: math.ceil(max([widths[key] for key in points if placed[key][0] == side], default=-2. * pad) + 2 * pad)
              for side in ('left', 'right')}
    canvas = Image.new('RGB', (image.width + column['left'] + column['right'], image.height), (255, 255, 255))
    canvas.paste(image.convert('RGB'), (column['left'], 0))
    draw = ImageDraw.Draw(canvas)
    for key, (side, y) in placed.items():
        x, end = points[key][0] + column['left'], points[key][1]
        start = column['left'] - pad * .6 if side == 'left' else column['left'] + image.width + pad * .6
        dot = max(2.5, size / 5.)
        # A light line under the dark one: it is seen on a dark part as well.
        draw.line([(start, y), (x, end)], fill=(255, 255, 255), width=max(3, size // 5))
        draw.ellipse([x - dot - 1.5, end - dot - 1.5, x + dot + 1.5, end + dot + 1.5], fill=(255, 255, 255))
        draw.line([(start, y), (x, end)], fill=(30, 30, 30), width=max(1, size // 12))
        draw.ellipse([x - dot, end - dot, x + dot, end + dot], fill=(200, 30, 30))
        at = start - pad * .3 - widths[key] if side == 'left' else start + pad * .3
        draw.text((at, y), texts[key], fill=(20, 20, 20), font=font, anchor='lm')
    return canvas, column['left']

