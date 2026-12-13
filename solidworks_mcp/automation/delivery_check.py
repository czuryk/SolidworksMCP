"""Kernel, extents and feature health of a saved part, kept per revision beside the part.

The delivery check of inspect_model(precision='delivery') and the preflight of export_model are
the same check. Its result is written to .solidworks-mcp-history/<part>/delivery-check.json under
the key revision + program hash + configuration: an export right after the inspection of the same
revision, or a second export, reads it instead of asking the kernel again. After an edit only the
bodies whose geometry fingerprint changed are checked by the kernel; the others keep the verdict of
the revision that checked them. The feature health of the whole tree is always read again.

All COM reads run inside one CommandInProgress scope: on a 1200-feature part a read outside it
costs 0.1-0.4 s, inside it about a millisecond.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import com_get
from .runtime import atomic_json_write

# 2: extents are robust_bbox (GetExtremePoint checked against the tessellation), not GetExtremePoint alone.
CHECK_VERSION = 2
KEPT_BODY_ENTRIES = 64


def cache_path(document_path):
    path = Path(document_path)
    return path.parent / '.solidworks-mcp-history' / path.stem / 'delivery-check.json'


def _load(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) and value.get('check_version') == CHECK_VERSION else None
    except (OSError, ValueError):
        return None


def body_fingerprint(automation, body, bbox):
    """Geometry identity of a body: face count, exact extents, volume and area (mm)."""
    props = automation._body_mass_props(body, 'mm') or {}
    return {'face_count': int(com_get(body, 'GetFaceCount')),
            'bbox': [round(v, 5) for v in bbox['min'] + bbox['max']],
            'volume': round(float(props.get('volume_exact', 0.)), 4),
            'area': round(float(props.get('surface_area', 0.)), 4)}


def feature_issues(automation, doc):
    """Every feature of the tree that reports an error or a warning, in tree order, once each (an absorbed sketch
    comes twice in the walk: at the top and under the feature that absorbed it)."""
    from .feature_index import first_of_each, tree_entries
    return [{'feature': entry.name, 'code': entry.error[0], 'warning': entry.error[1]}
            for entry in first_of_each(tree_entries(automation, doc, errors=True)) if entry.error[0]]


def delivery_check(automation, doc, document_path, record, revision, configuration, bodies, progress=None):
    """{body name: {bbox, kernel_health, fingerprint}} plus feature issues; cached per revision.

    bodies: {name: IBody2}. progress(phase, **details) publishes the phase and body.
    Raises nothing for unhealthy bodies: the caller decides; feature issues are returned.
    """
    from .model_inspection import body_extents, kernel_health, extent_report
    report = progress or (lambda *args, **kwargs: None)
    started = time.perf_counter()
    key = {'revision': revision, 'configuration': configuration,
           'program_hash': (record or {}).get('program', {}).get('program_hash')}
    path = cache_path(document_path)
    stored = _load(path) or {'check_version': CHECK_VERSION, 'bodies': [], 'last': None}
    last = stored.get('last') or {}
    if last.get('key') == key and set(last.get('bodies', {})) == set(bodies):
        report('preflight_cache', cached_revision=revision)
        return {**last, 'cache': 'hit', 'elapsed_ms': round((time.perf_counter() - started) * 1000)}
    known = stored.get('bodies') or []
    result, reused, checked = {}, [], []
    report('preflight_extents', completed=0, total=len(bodies), unit='bodies')
    extents = body_extents(automation, doc, bodies)
    for index, (name, body) in enumerate(sorted(bodies.items())):
        report('preflight_extents', body=name, completed=index, total=len(bodies), unit='bodies')
        if name not in extents:
            raise ProgramError('NATIVE_MEASUREMENT_FAILED', 'Cannot read the native extents of ' + name, body=name)
        bbox, extent = extents[name]
        fingerprint = body_fingerprint(automation, body, bbox)
        previous = next((item for item in reversed(known)
                         if item.get('name') == name and item.get('fingerprint') == fingerprint
                         and item.get('kernel_health', {}).get('passed')), None)
        if previous is not None:
            health = {**previous['kernel_health'], 'from_revision': previous.get('revision')}
            reused.append(name)
        else:
            report('preflight_kernel', body=name, completed=index, total=len(bodies), unit='bodies')
            health = kernel_health(body)
            checked.append(name)
        public = extent_report(extent)
        result[name] = {'bbox': bbox, 'kernel_health': health, 'fingerprint': fingerprint,
                        'extent': {'method': public['bbox_method'],
                                   **({'uncertainty_mm': public['bbox_uncertainty_mm']}
                                      if 'bbox_uncertainty_mm' in public else {}),
                                   'disagreements': public.get('extent_disagreements', [])},
                        'extreme_points_mm': {side: [[round(v, 5) for v in point] for point in points]
                                              for side, points in (extent.get('points') or {}).items()}}
    report('preflight_features')
    issues = feature_issues(automation, doc)
    last = {'key': key, 'bodies': result, 'feature_issues': issues, 'checked_at': time.time(),
            'kernel_checked': checked, 'kernel_reused': reused}
    # Bodies the kernel accepted stay reusable for later revisions while their geometry is unchanged.
    entries = [item for item in known if not any(item.get('name') == name and item.get('fingerprint') ==
                                                 value['fingerprint'] for name, value in result.items())]
    entries += [{'name': name, 'fingerprint': value['fingerprint'], 'kernel_health':
                 {k: v for k, v in value['kernel_health'].items() if k != 'from_revision'},
                 'revision': revision} for name, value in result.items() if name in checked]
    stored.update(bodies=entries[-KEPT_BODY_ENTRIES:], last=last if not issues else None)
    try:
        atomic_json_write(path, stored)
    except OSError:
        pass       # The cache saves time; a part in a read-only folder is still checked.
    return {**last, 'cache': 'partial' if reused else 'miss',
            'elapsed_ms': round((time.perf_counter() - started) * 1000)}


def require_healthy(check):
    if check['feature_issues']:
        raise ProgramError('NATIVE_REBUILD_FAILED', 'Native feature errors or warnings', features=check['feature_issues'])
