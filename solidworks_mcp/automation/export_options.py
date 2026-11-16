"""Exports with temporary SolidWorks options: coloured STEP, named 3MF objects, saved copies.

System options (ISldWorks user preferences) are set for one export, read back, and restored in
finally whatever happens. Constants come from swconst.tlb by name; the numeric values seen on
SW2026 are the fallback.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import resolve_solidworks_constant, typed

STEP_APPEARANCE = {'swStepAP': 214, 'swStepExportFaceEdgeProps': True, 'swStepExportAppearances': True}
THREE_MF_APPEARANCE = {'sw3MFAppearances': True}
FALLBACK_IDS = {'swStepAP': 75, 'swStepExportFaceEdgeProps': 397, 'swStepExportAppearances': 787,
                'sw3MFAppearances': 636}


def constant(name):
    if isinstance(name, int):
        return name
    try:
        return resolve_solidworks_constant(name)
    except Exception:
        if name in FALLBACK_IDS:
            return FALLBACK_IDS[name]
        raise ProgramError('UNKNOWN_CONSTANT', f'SolidWorks constant {name} is unavailable')


@contextmanager
def user_preferences(app, preferences):
    """Set system options for the duration of the block; yields {name: value read back}."""
    native = typed(app, 'ISldWorks') or app
    saved, applied = [], {}
    try:
        for name, value in (preferences or {}).items():
            ident = constant(name)
            if isinstance(value, bool):
                old = bool(native.GetUserPreferenceToggle(ident))
                native.SetUserPreferenceToggle(ident, value)
                back = bool(native.GetUserPreferenceToggle(ident))
                kind = 'toggle'
            elif isinstance(value, int):
                old = int(native.GetUserPreferenceIntegerValue(ident))
                native.SetUserPreferenceIntegerValue(ident, int(value))
                back = int(native.GetUserPreferenceIntegerValue(ident))
                kind = 'int'
            else:
                old = float(native.GetUserPreferenceDoubleValue(ident))
                native.SetUserPreferenceDoubleValue(ident, float(value))
                back = float(native.GetUserPreferenceDoubleValue(ident))
                kind = 'double'
            saved.append((kind, ident, old))
            applied[name] = back
        yield applied
    finally:
        for kind, ident, old in reversed(saved):
            try:
                if kind == 'toggle':
                    native.SetUserPreferenceToggle(ident, old)
                elif kind == 'int':
                    native.SetUserPreferenceIntegerValue(ident, old)
                else:
                    native.SetUserPreferenceDoubleValue(ident, old)
            except Exception:
                pass


def export_with_preferences(automation, path, preferences):
    """automation.export_file(path) with temporary options; returns (result, applied options)."""
    with user_preferences(automation.app, preferences) as applied:
        result = automation.export_file(str(path))
    return result, applied


def step_colours(path):
    """Colour records of a STEP file: COLOUR_RGB entries and styled items."""
    text = Path(path).read_text(encoding='latin-1', errors='replace')
    return {'colour_rgb': len(re.findall(r'COLOUR_RGB\s*\(', text)),
            'styled_items': len(re.findall(r'STYLED_ITEM\s*\(', text)),
            'schema': (re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text) or [None, None])[1]}


def rename_3mf_objects(path, body_boxes):
    """Give the mesh objects of a 3MF the names of the bodies whose boxes they match.

    SolidWorks names them body<number>; the box of each object's vertices is matched with the
    native body boxes (nearest corners). Returns {'objects', 'renamed', 'unmatched'}.
    """
    import numpy as np
    source = Path(path)
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        model_name = next((n for n in names if n.lower().endswith('3dmodel.model')), None)
        if model_name is None:
            return {'objects': 0, 'renamed': 0, 'error': 'no 3D model part in the 3MF'}
        text = archive.read(model_name).decode('utf-8')
        contents = {n: archive.read(n) for n in names}
    unit = (re.search(r'<model[^>]*\bunit="(\w+)"', text) or [None, 'millimeter'])[1]
    scale = {'micron': .001, 'millimeter': 1., 'centimeter': 10., 'inch': 25.4, 'foot': 304.8, 'meter': 1000.}.get(unit, 1.)
    boxes = {name: (np.asarray(box['min'], float), np.asarray(box['max'], float)) for name, box in body_boxes.items()}
    pattern = re.compile(r'<object\b([^>]*)>(.*?)</object>', re.S)
    used, renamed, unmatched, count = set(), 0, [], 0

    def replace(match):
        nonlocal renamed, count
        count += 1
        attributes, body = match.group(1), match.group(2)
        points = re.findall(r'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"', body)
        if not points:
            return match.group(0)
        values = np.asarray(points, float) * scale
        low, high = values.min(axis=0), values.max(axis=0)
        best, score = None, None
        for name, (a, b) in boxes.items():
            if name in used:
                continue
            distance = float(np.abs(low - a).sum() + np.abs(high - b).sum())
            if score is None or distance < score:
                best, score = name, distance
        if best is None or score > 1.:
            unmatched.append(re.search(r'\bname="([^"]*)"', attributes).group(1)
                             if re.search(r'\bname="([^"]*)"', attributes) else None)
            return match.group(0)
        used.add(best)
        renamed += 1
        safe = best.replace('&', '&amp;').replace('"', '&quot;').replace('<', '&lt;')
        if re.search(r'\bname="[^"]*"', attributes):
            attributes = re.sub(r'\bname="[^"]*"', f'name="{safe}"', attributes)
        else:
            attributes += f' name="{safe}"'
        return f'<object{attributes}>{body}</object>'

    text = pattern.sub(replace, text)
    contents[model_name] = text.encode('utf-8')
    handle, temporary = tempfile.mkstemp(suffix='.3mf', dir=str(source.parent))
    os.close(handle)
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                archive.writestr(name, contents[name])
        shutil.move(temporary, source)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {'objects': count, 'renamed': renamed, 'unmatched': [u for u in unmatched if u]}


def save_as_copy(automation, path, preferences=None):
    """Save the active document under another format (by extension) with temporary options."""
    result, applied = export_with_preferences(automation, path, preferences or {})
    if not result.get('success'):
        raise ProgramError('EXPORT_FAILED', result.get('message', 'SaveAs failed'), path=str(path))
    return {'path': str(path), 'options': applied, 'size_bytes': os.path.getsize(path)}
