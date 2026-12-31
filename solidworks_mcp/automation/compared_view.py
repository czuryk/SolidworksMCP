"""Two states of a model in one picture with one camera: the document on the
left, on the right another part or assembly, a kept state of the same part, or what a shape program would build.

Before and after were put side by side by a script that had to find a common scale. Both sides are framed here by the
box of both, so what is larger in the picture is larger in the model.
"""

from __future__ import annotations

import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from ..shape_program import ProgramError

GAP_PX = 12
PREVIOUS = 'previous'


def kept_file(document_path, wanted):
    """The file of a kept state of the document: 'previous' (what the last edit replaced), or a label or an id of
    history(document_path)."""
    from .state_history import find_state, kept_entries
    if wanted != PREVIOUS:
        return find_state(document_path, wanted)
    entries = kept_entries(document_path)
    if not entries:
        raise ProgramError('NO_HISTORY', 'No earlier state of this document is kept', document_path=str(document_path))
    return entries[-1]


def other_side(document_path, value):
    """{'kind': 'document' | 'state' | 'program', 'path', 'label'} of compare_with."""
    if not isinstance(value, str) or not value.strip():
        raise ProgramError('INVALID_ARGUMENT', "compare_with is the path of a part, an assembly or a shape program (.py), "
                           "'previous', or a kept state of history(document_path)", argument='compare_with')
    path = Path(value)
    if path.is_absolute():
        if not path.is_file():
            raise ProgramError('DOCUMENT_NOT_FOUND', f'compare_with names no file: {value}', argument='compare_with')
        suffix = path.suffix.lower()
        if suffix in ('.sldprt', '.sldasm'):
            return {'kind': 'document', 'path': str(path), 'label': path.name}
        if suffix == '.py':
            return {'kind': 'program', 'path': str(path), 'label': path.name}
        raise ProgramError('INVALID_ARGUMENT', 'compare_with takes .SLDPRT, .SLDASM or .py', argument='compare_with')
    if Path(document_path).suffix.lower() != '.sldprt':
        raise ProgramError('INVALID_ARGUMENT', 'a kept state of an assembly shows the parts of today: compare_with takes '
                           'the state of a part, or the path of another assembly', argument='compare_with')
    entry = kept_file(document_path, value.strip())
    return {'kind': 'state', 'path': str(entry), 'label': f'{Path(document_path).name}: {value.strip()}'}


@contextmanager
def opened(automation, side):
    """The path of a document that shows the other side: a kept state as a copy with a name of its own (SolidWorks opens
    no two files of one name). What was not open before is closed afterwards."""
    if side['kind'] == 'program':
        yield side['path']
        return
    source, folder = Path(side['path']), None
    path = str(source)
    if side['kind'] == 'state':
        folder = Path(tempfile.mkdtemp(prefix='sw-compare-'))
        path = str(folder / f'{source.parent.name}_{source.stem}{source.suffix}')
        shutil.copy2(source, path)
    was_open = automation.open_document_at(path) is not None
    try:
        yield path
    finally:
        try:
            if not was_open:
                automation.close_document(document_path=path)
        finally:
            if folder is not None:
                shutil.rmtree(folder, ignore_errors=True)


def program_meshes(path, folder):
    """{name: triangles in mm} of what a shape program or an assembly program would build (its draft)."""
    from .assembly_program import _drafted, _placed_solids, is_assembly_request, resolve, run_assembly_program
    from ..mesh_gap import solid_triangles
    text = Path(path).read_text(encoding='utf-8-sig')
    if is_assembly_request(text):
        found = _placed_solids(resolve(run_assembly_program(text, None, folder), folder))
    else:
        found = {'draft': _drafted(text, {})['solid']}
    found = {name: solid_triangles(solid) for name, solid in found.items() if solid is not None and not solid.is_empty()}
    if not found:
        raise ProgramError('PROGRAM_DRAFT_EMPTY', 'The draft of the program has no solid to show', path=str(path))
    return found


def joined(left, right, texts):
    """One picture of two of the same height with a caption over each; what is added on the left and above in px."""
    from PIL import Image, ImageDraw
    from ..view_labels import font_of
    size = max(14, round(max(left.size) / 50))
    font, head = font_of(size), round(size * 1.8)
    height = max(left.height, right.height)
    canvas = Image.new('RGB', (left.width + GAP_PX + right.width, height + head), (255, 255, 255))
    canvas.paste(left.convert('RGB'), (0, head))
    canvas.paste(right.convert('RGB'), (left.width + GAP_PX, head))
    draw = ImageDraw.Draw(canvas)
    for text, x in zip(texts, (0, left.width + GAP_PX)):
        draw.text((x + size * .4, head / 2.), text, fill=(20, 20, 20), font=font, anchor='lm')
    return canvas, head


def rescaled(image, mapping, wanted):
    """The picture of another window brought to the scale and the centre of wanted (both mappings of one direction)."""
    from PIL import Image
    ratio = wanted['px_per_mm'] / mapping['px_per_mm']
    shift = [a - b for a, b in zip(wanted['centre_mm'], mapping['centre_mm'])]
    offset = [sum(s * d for s, d in zip(shift, mapping[key])) * mapping['px_per_mm'] for key in ('right', 'down')]
    centre = [mapping['centre_px'][k] + offset[k] for k in (0, 1)]
    if abs(ratio - 1.) < 1e-4 and all(abs(a - b) < .5 for a, b in zip(centre, wanted['centre_px'])):
        return image
    # PIL maps a pixel of the answer to one of the source.
    data = (1. / ratio, 0., centre[0] - wanted['centre_px'][0] / ratio,
            0., 1. / ratio, centre[1] - wanted['centre_px'][1] / ratio)
    corner = image.convert('RGB').getpixel((1, 1))
    return image.convert('RGB').transform(image.size, Image.AFFINE, data, Image.BICUBIC, fillcolor=corner)


def model_box(automation, path):
    """{'min', 'max'} mm of what an open or closed document shows."""
    from .assembly_reading import is_assembly
    from .shape_observation import CURRENT_REVISION, assembly_view_facts, collect_facts, framed_extents, require_target
    doc, record, revision = require_target(automation, path, CURRENT_REVISION, assembly=True)
    if is_assembly(doc):
        return assembly_view_facts(automation, doc)[1]
    facts, box, _ = collect_facts(automation, doc, record, None, revision, max_bodies=256, full_facts=0)
    return framed_extents(automation, doc, facts, box)[1]


def compared(automation, observe_one, document_path, value, views, width, directory, crop=None):
    """Pictures <view>.png of the document beside compare_with. observe_one(path, frame_box, directory, main) observes a
    document framed together with a box. crop(images): the rectangle both sides are cut to (fit='content'), or None.
    Answers (data of the document, images, what it was compared with)."""
    import hashlib

    from PIL import Image

    from ..mesh_painter import paint
    from ..reference_probe import PALETTE
    from .shape_observation import look_direction, normalize_views, united
    side = other_side(document_path, value)
    specs = {spec['name']: spec for spec in normalize_views(views)}
    if any(spec.get('framing') for spec in specs.values()):
        raise ProgramError('INVALID_VIEWS', 'compare_with frames both models together: cameras without box_mm and fit')
    with opened(automation, side) as other_path:
        meshes = program_meshes(other_path, str(Path(document_path).parent)) if side['kind'] == 'program' else None
        if meshes is None:
            box = model_box(automation, other_path)
        else:
            points = np.concatenate([triangles.reshape(-1, 3) for triangles in meshes.values()])
            box = {'min': points.min(axis=0).tolist(), 'max': points.max(axis=0).tolist()}
        data = observe_one(document_path, box, directory, True)
        other = None if meshes is not None else observe_one(other_path, united([data['bbox_mm'], box]),
                                                               str(Path(directory) / 'other'), False)
    right = {frame['view']: frame for frame in (other or {}).get('images') or []}
    images = []
    for frame in data['images']:
        name, mapping = frame['view'], frame['mapping']
        with Image.open(frame['path']) as source:
            left = source.convert('RGB')
        if meshes is not None:
            colours = {'draft': (176, 190, 210)} if 'draft' in meshes else {
                key: PALETTE[index % len(PALETTE)] for index, key in enumerate(meshes)}
            drawn, _ = paint(meshes, colours, mapping, look_direction(specs[name]), left.size)
        else:
            with Image.open(right[name]['path']) as source:
                drawn = rescaled(source.convert('RGB'), right[name]['mapping'], mapping)
        area = crop([left, drawn]) if crop is not None and left.size == drawn.size else None
        if area is not None:
            # One rectangle for both: the scale and the places stay comparable.
            left, drawn = left.crop(area), drawn.crop(area)
            mapping['centre_px'] = [round(mapping['centre_px'][k] - area[k], 2) for k in (0, 1)]
            frame['crop_px'] = list(area)
        both, head = joined(left, drawn, (Path(document_path).name, side['label']))
        both.save(frame['path'])
        mapping['centre_px'] = [mapping['centre_px'][0], round(mapping['centre_px'][1] + head, 2)]
        frame.update(size_px=list(both.size), sha256=hashlib.sha256(Path(frame['path']).read_bytes()).hexdigest(),
                     right_side={'offset_px': [left.width + GAP_PX, 0], 'shows': side['label']})
        images.append(frame)
    for frame in right.values():
        Path(frame['path']).unlink(missing_ok=True)
    if right:
        for folder in {Path(frame['path']).parent for frame in right.values()} | {Path(directory) / 'other'}:
            try:
                folder.rmdir()
            except OSError:
                pass
    return data, images, {'with': side['label'], 'kind': side['kind'],
                          'bbox_mm': {key: [round(float(v), 3) for v in box[key]] for key in ('min', 'max')}}
