"""The weight of a part: megabytes of its file and faces of its bodies, before and after a build; COM-free.

Two channels 1.5 mm wide through 12 points took a part from 1.2 to 23.6 MB, a scoop with
a mesh of ribs came out with 1 494 faces instead of 600; both were seen after the build and designed again. The answers
of create and edit give both numbers, analyze foretells the faces, and a jump names the components behind it.
"""

from __future__ import annotations

import collections
from pathlib import Path

JUMP = 2.                  # times as much as before
LEAST_FACES = 100          # and at least so many more faces
LEAST_MB = 3.              # or so many more megabytes
NAMED = 5


def megabytes(path):
    """Size of a file in MB, or None."""
    try:
        return round(Path(path).stat().st_size / 1e6, 2)
    except (OSError, TypeError, ValueError):
        return None


def native_faces(native):
    """Faces of the bodies a part ends with, from the component map of its record; None for a record without them."""
    counts = [record.get('face_count') for record in ((native or {}).get('components') or {}).values()
              if isinstance(record, dict) and not record.get('consumed_by') and not record.get('sheets')]
    counts = [int(count) for count in counts if isinstance(count, (int, float)) and count > 0]
    return sum(counts) if counts else None


def spline_sweeps(program):
    """Components whose sweeps leave spline faces: a tube through points, a helix, a tube of several radii."""
    found = []
    for node in (program or {}).get('nodes') or []:
        g = node.get('geometry') or {}
        if node.get('kind') == 'variable_tube' or (node.get('kind') == 'tube' and (
                g.get('helix') or (len(g.get('points') or ()) > 2 and g.get('recipe') != 'pipe_lines_v2'))):
            found.append(node['id'])
    return found


def standing(path, native):
    """{'file_mb', 'faces'} of a part as it is on disk; what is not known is left out."""
    size, faces = megabytes(path), native_faces(native)
    return {**({} if size is None else {'file_mb': size}), **({} if faces is None else {'faces': faces})}


def _jumped(before, after, least):
    return bool(before) and after is not None and after >= JUMP * before and after - before >= least


def faces_warning(before, after, sources=None, predicted=False):
    """FACE_COUNT_JUMP. sources: {component: faces it makes} of the new part."""
    top = collections.Counter(sources or {}).most_common(NAMED)
    named = ', '.join(f'{name} ({count})' for name, count in top[:3])
    return {'code': 'FACE_COUNT_JUMP', 'before': before, 'after': after, **({'predicted': True} if predicted else {}),
            **({'components': [name for name, _ in top], 'faces_by_component': dict(top)} if top else {}),
            'action': f"{'the part will have' if predicted else 'the part has'} {after} faces instead of {before}: every "
                      'edit, view and export takes longer and the file grows'
                      + (f'. Most of them come from {named}' if named else '')
                      + '. Of a dense pattern draw one direction as a single wavy face (an outline with a spline, '
                      'extruded) and the other as straight ribs a little higher, or repeat it less often'}


def size_warning(before, after, program):
    """FILE_SIZE_JUMP: megabytes before and after, with the components that weigh most."""
    splines = spline_sweeps(program)
    return {'code': 'FILE_SIZE_JUMP', 'before_mb': before, 'after_mb': after,
            **({'components': splines[:NAMED]} if splines else {}),
            'action': f'the file grew from {before:g} to {after:g} MB' + (
                f". Sweeps along a spline weigh most ({', '.join(splines[:3])}): model.pipe makes the same channel of "
                'cylinders and tori' if splines else '')}


def built(path, native, program, before=None, drafted=None):
    """({'file_mb', 'faces'} with before and after, warnings) of a part just saved; before: standing() of the part it was
    or replaced."""
    before, after, entries, warnings = before or {}, standing(path, native), {}, []
    for key in ('file_mb', 'faces'):
        if key in after:
            entries[key] = {**({'before': before[key]} if before.get(key) is not None else {}), 'after': after[key]}
    if _jumped(before.get('faces'), after.get('faces'), LEAST_FACES):
        warnings.append(faces_warning(before['faces'], after['faces'], sources(program, drafted)))
    if _jumped(before.get('file_mb'), after.get('file_mb'), LEAST_MB):
        warnings.append(size_warning(before['file_mb'], after['file_mb'], program))
    return entries, warnings


def sources(program, drafted):
    """{component: faces it makes} of the drafted part, or {}."""
    from .face_count import face_makers
    total = collections.Counter()
    try:
        for found in (face_makers(program, drafted) if drafted is not None else {}).values():
            total.update(found)
    except Exception:                      # a hint inside a warning; the numbers stand without it
        return {}
    total.pop('', None)
    return dict(total)


def planned(program, draft, native):
    """({'faces': {'now', 'predicted'}}, warnings) of an edit plan, from the draft of its answer."""
    counts, before = draft.get('predicted_faces') or {}, native_faces(native)
    if before is None or not counts or set(counts) != set(draft.get('bodies') or {}):
        return {}, []
    after = sum(counts.values())
    if not _jumped(before, after, LEAST_FACES):
        return {'faces': {'now': before, 'predicted': after}}, []
    from .shape_draft import draft_components
    warning = faces_warning(before, after, sources(program, draft_components(program)), predicted=True)
    return {'faces': {'now': before, 'predicted': after}}, [warning]
