"""loft_checked: a boss or a cut lofted through profile sketches, its result checked against the sections.

Measured on SW2026 SP2.1 (13.12.2026, probe l1 in %TEMP%\\sw-mcp-rest\\probes): the profile sketches selected as
feature objects with mark 1 in their order, then IFeatureManager.InsertProtrusionBlend2 (18 arguments) or
InsertCutBlend (12) build the loft. Between two profiles on parallel planes its volume is close to the frustum
h/3 (A1 + A2 + sqrt(A1 A2)) of their areas and the distance between the planes: circle R10 to R5 over 20 mm read
3664.9303 mm3 against 3665.1914 (0.9999), a square 20 to a circle R6 1.0033, three sections 0.9913, a cut through a
block 2345.6776 against 2345.7225. A square lofted to the same square turned 45 degrees (the corners matched round)
read 0.9024: a twisted loft is pinched, so the check names it (VOLUME_OFF_SECTIONS) and deletes it again.

The frustum is exact only for similar sections and a lower bound for an untwisted loft between dissimilar ones (the
review of 6.46.0rc31, probe p1 in %TEMP%\\sw-mcp-fixes\\probes: a rectangle 40 x 10 to a square 10 x 10 over 20 mm
read 5000 mm3 against 4666.7, 1.0714), so a new body is checked against it from below only, and a cut or a merged
boss not at all (part of the loft may lie outside the body). A profile of a 3D sketch has no region: SolidWorks lofts
through its one closed contour selected with mark 1 (the same probe), with no estimate (no plane).
"""

from __future__ import annotations

import math
import time

from . import body_guard
from . import extrude_checked as ec
from . import script_helpers as helpers
from .com_utils import com_get, create_select_data
from .feature_health import error_name, native
from .sweep_checked import SKETCH_TYPES, _bodies, _refused, path_feature, profile_facts

KINDS = ('boss', 'cut')
PROFILE_MARK, GUIDE_MARK, SCOPE_MARK = 1, 2, 8
VOLUME_TOLERANCE = 0.05            # share of the frustum estimate a new body may stay under it: untwisted lofts
                                   # read 0.9913 (three sections) and up (1.0714 between dissimilar sections), a 45
                                   # degree twist 0.9024 (SW2026)
SKETCH_3D = '3DProfileFeature'
PARALLEL_COS = 0.9999
REASONS = {'volume_sections': 'VOLUME_OFF_SECTIONS', 'kernel_faults': 'KERNEL_FAULTS', **ec.REASONS}


class LoftSelectionError(LookupError):
    """A profile, a guide or a scope body could not be selected."""


# ---------------------------------------------------------------------------------------------
# The estimate (pure)
# ---------------------------------------------------------------------------------------------

def frustum(first_area, second_area, height):
    """The volume of a frustum of two parallel sections, mm3: exact for similar sections, less than an untwisted loft
    between dissimilar ones (by Brunn-Minkowski: a rectangle 40 x 10 to a square 10 x 10 over 20 mm is 5000 mm3, the
    frustum 4666.7)."""
    return height / 3. * (first_area + second_area + math.sqrt(max(first_area, 0.) * max(second_area, 0.)))


def sections_estimate(sections):
    """(the expected volume in mm3 or None, why there is none): the frustums between neighbouring profiles on
    parallel planes, from their areas and the distance between the planes."""
    total = 0.
    for first, second in zip(sections, sections[1:]):
        normal, other = first.get('normal'), second.get('normal')
        if normal is None or other is None:
            return None, 'a 3D sketch profile has no plane'
        if first.get('area_mm2') is None or second.get('area_mm2') is None:
            return None, 'a profile without exactly one closed region'
        if abs(sum(a * b for a, b in zip(normal, other))) < PARALLEL_COS:
            return None, 'neighbouring profiles on planes that are not parallel'
        height = abs(sum(n * (q - p) for n, p, q in zip(normal, first['origin'], second['origin'])))
        if height < 1e-6:
            return None, f"the profiles {first['name']} and {second['name']} lie in one plane"
        total += frustum(first['area_mm2'], second['area_mm2'], height)
    return total, None


def checks_volume(kind, merged, expected):
    """Whether the frustum estimate checks the loft: a new body only (the frustum bounds no cut or merged boss)."""
    return kind == 'boss' and not merged and expected is not None and expected > 0


def volume_problem(kind, merged, delta, expected, tolerance=VOLUME_TOLERANCE):
    """A new lofted body holds at least about the frustum estimate: exactly it between similar sections, more between
    dissimilar ones, less only when the loft is twisted. A cut removes and a merged boss adds no amount the frustum
    bounds (part of the loft may lie outside the body; a loft between dissimilar sections is larger), so they are not
    checked against it."""
    if not checks_volume(kind, merged, expected):
        return None
    if delta < expected * (1. - tolerance):
        return {'check': 'volume_sections', 'expected_mm3': round(expected, 4), 'actual_mm3': round(delta, 4),
                'ratio': round(delta / expected, 4), 'min_mm3': round(expected * (1. - tolerance), 4),
                'note': 'a loft through parallel profiles holds at least about the frustum of their areas (exactly '
                        'it between similar sections, more between dissimilar ones): much less means a twisted '
                        'loft (the start points of the profiles do not match round); volume_tolerance or expect '
                        'accepts an intended twist'}
    return None


def fault_counts(automation, doc, names):
    """{body name: kernel fault count (IBody2.Check3), None when unreadable} of the named solid bodies."""
    return {str(com_get(body, 'Name')): helpers._kernel_count(body) for body in _bodies(automation, doc, names)}


def new_faults(before, after, before_names, after_names):
    """[{body, faults, before}] of the bodies whose kernel faults the loft increased (the review of 6.46.0rc31: old
    faults of a body made every loft fail): a body against its own count before, a body under a new name against the
    bodies that are gone (a body called after its feature takes the name of a cut that changes it). Pure."""
    gone = [name for name in before_names if name not in after_names]
    found = []
    for name, count in after.items():
        if not count:
            continue
        base = (before.get(name) or 0) if name in before else sum(before.get(item) or 0 for item in gone)
        if count > base:
            found.append({'body': name, 'faults': count, 'before': base})
    return found


# ---------------------------------------------------------------------------------------------
# The profiles and the native loft
# ---------------------------------------------------------------------------------------------

def profile_feature(target, doc):
    """The feature of a profile sketch (2D or 3D), else ValueError."""
    item = helpers.as_feature(target, doc)
    kind = str(com_get(item, 'GetTypeName2', default='') or '')
    if kind not in SKETCH_TYPES:
        raise ValueError(f'a loft profile is a sketch (2D or 3D), not a {kind or "feature"}')
    return item


def closed_contours(sketch):
    """The closed contours of a sketch (ISketch.GetSketchContours)."""
    return [contour for contour in list(com_get(sketch, 'GetSketchContours', default=None) or [])
            if bool(com_get(contour, 'IsClosed', default=False))]


def section_facts(item):
    """{name, regions, area_mm2 (one closed region only), normal and origin of a 2D sketch (model)}. A 3D sketch has no
    region (probe p1 of the review fixes): regions counts its closed contours, sketch_3d true, no area or plane."""
    sketch = native(com_get(native(item, 'IFeature'), 'GetSpecificFeature2'), 'ISketch')
    if str(com_get(item, 'GetTypeName2', default='') or '') == SKETCH_3D:
        contours = list(com_get(sketch, 'GetSketchContours', default=None) or [])
        return {'name': str(com_get(item, 'Name')), 'regions': len(closed_contours(sketch)), 'area_mm2': None,
                'sketch_3d': True, 'contours': len(contours)}
    regions = list(com_get(sketch, 'GetSketchRegions', default=None) or [])
    area, _, exact = profile_facts(item, None)
    facts = {'name': str(com_get(item, 'Name')), 'regions': len(regions),
             'area_mm2': round(area, 6) if area and exact else None}
    if str(com_get(item, 'GetTypeName2', default='') or '') == 'ProfileFeature':
        facts['normal'] = ec.sketch_normal(sketch)
        facts['origin'] = [round(v, 6) for v in helpers.sketch_to_model(sketch, [[0, 0, 0]])[0]]
    return facts


def select_profile(doc, item, append):
    """A profile with mark 1: a 2D sketch as its feature, a 3D sketch as its one closed contour (SolidWorks lofts
    through both, probe p1 of the review fixes; the contour says which loop). True when selected."""
    if str(com_get(item, 'GetTypeName2', default='') or '') == SKETCH_3D:
        sketch = com_get(native(item, 'IFeature'), 'GetSpecificFeature2', default=None)
        contours = closed_contours(sketch)
        return len(contours) == 1 and bool(contours[0].Select2(bool(append), create_select_data(doc, PROFILE_MARK)))
    return bool(native(item, 'IFeature').Select2(bool(append), PROFILE_MARK))


def build_loft(doc, kind, profiles, guides=(), scope=(), merge=False, closed=False):
    """One native loft: the profiles (mark 1, in order; the contour of a 3D sketch), the guides (mark 2), the scope
    bodies (mark 8, AutoSelect off), then InsertProtrusionBlend2 or InsertCutBlend. The feature or None;
    LoftSelectionError when a selection fails."""
    doc.ClearSelection2(True)
    try:
        for index, item in enumerate(profiles):
            if not select_profile(doc, item, index > 0):
                raise LoftSelectionError(f"the profile {com_get(item, 'Name')}")
        for item in guides:
            if not native(item, 'IFeature').Select2(True, GUIDE_MARK):
                raise LoftSelectionError(f"the guide {com_get(item, 'Name')}")
        for body in scope:
            if not native(body, 'IBody2').Select2(True, create_select_data(doc, SCOPE_MARK)):
                raise LoftSelectionError(f"the body {com_get(body, 'Name')}")
        manager = native(doc.FeatureManager, 'IFeatureManager')
        scoped = bool(scope)
        if kind == 'cut':
            # (Closed, KeepTangency, ForceNonRational, TessToleranceFactor, StartMatchingType, EndMatchingType,
            #  IsThinBody, Thickness1, Thickness2, ThinType, UseFeatScope, UseAutoSelect)
            feature = manager.InsertCutBlend(bool(closed), True, False, 1.0, 0, 0, False, 0.0, 0.0, 0, scoped,
                                             not scoped)
        else:
            # (..., StartTangentLength, EndTangentLength, StartTangentDir, EndTangentDir, IsThinBody, Thickness1,
            #  Thickness2, ThinType, Merge, UseFeatScope, UseAutoSelect, GuideCurveInfluence)
            feature = manager.InsertProtrusionBlend2(bool(closed), True, False, 1.0, 0, 0, 1.0, 1.0, True, True,
                                                     False, 0.0, 0.0, 0, bool(merge), scoped,
                                                     bool(merge) and not scoped, 0)
    finally:
        doc.ClearSelection2(True)
    return feature


def _diagnose(sections, guides, why):
    """Why SolidWorks made no loft, as far as the profiles tell."""
    diagnosis = {}
    several = [item['name'] for item in sections if item['regions'] > 1]
    if several:
        diagnosis.update(cause='PROFILE_SEVERAL_REGIONS', profiles=several)
    elif why and 'one plane' in why:
        diagnosis.update(cause='PROFILES_IN_ONE_PLANE', note=why)
    if guides:
        diagnosis['guides'] = 'every guide must touch every profile (a pierce point on each)'
    return diagnosis


# ---------------------------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------------------------

def loft_checked(kind, profiles, guides=None, scope=None, merge=False, expect=None, name=None, guard=True,
                 closed=False, volume_tolerance=VOLUME_TOLERANCE, doc=None):
    """A boss or cut lofted through profile sketches in their order, checked against the sections (mm).

    profiles: two or more closed profile sketches (2D, or a 3D sketch of one closed contour: no estimate then);
    guides: sketches or curve features that touch every profile. scope: the bodies a cut may change or a merged boss
    may join; merge True or a body name (that body only); default a new body. expect: as extrude_checked
    ({'volume_delta', 'bodies', 'probes'}); name: the feature, and the new body of an unmerged boss gets it as a name
    of its own (body_rename when SolidWorks refuses it). Checks: no feature error; between profiles on parallel
    planes a new body holds at least the frustum of their areas less volume_tolerance (exactly it between similar
    sections, more between dissimilar ones: VOLUME_OFF_SECTIONS names a twisted loft; the frustum bounds no cut or
    merged boss); no kernel faults the loft added (a body that had some before is checked against its count); the
    guard (bodies outside the scope unchanged, no new bodies); expect. A loft that fails a check is deleted again
    (part_changed false). Returns {ok, feature, sections, expected_volume_mm3, volume_delta_mm3, checks, bodies,
    result_body, ...} or {ok: false, reason, problems, diagnosis, part_changed}."""
    if kind not in KINDS:
        raise ValueError("kind is 'boss' or 'cut'")
    if isinstance(profiles, str) or len(list(profiles or [])) < 2:
        raise ValueError('profiles are two or more profile sketches, in their order along the loft')
    if not ec._positive(volume_tolerance) or volume_tolerance >= 1:
        raise ValueError('volume_tolerance is a share between 0 and 1')
    merge, scope = ec.merge_spec(kind, merge, scope)
    checks = ec.expect_spec(expect)
    started = time.perf_counter()
    automation, doc = helpers._context(doc)
    items = [profile_feature(profile, doc) for profile in profiles]
    guide_items = [path_feature(guide, doc) for guide in (guides or [])]
    scope_names = [str(com_get(helpers.as_body(body, doc), 'Name')) for body in scope]
    sections = [section_facts(item) for item in items]
    answer = {'kind': kind, 'profiles': [item['name'] for item in sections],
              'sections': [{key: item[key] for key in ('name', 'regions', 'area_mm2')} for item in sections],
              **({'guides': [str(com_get(item, 'Name')) for item in guide_items]} if guide_items else {}),
              **({'merge_with': scope_names} if merge and scope_names else {})}
    if name:
        from .build_helpers import exists
        if exists(name, doc):
            return _refused(answer, reason='NAME_TAKEN', name=name, part_changed=False)
    open_profiles = [item['name'] for item in sections if item['regions'] == 0]
    if open_profiles:
        return _refused(answer, reason='PROFILE_NOT_CLOSED', profiles=open_profiles, part_changed=False,
                        hint='every loft profile is a sketch with a closed region (a 3D sketch: one closed contour)')
    several = [item['name'] for item in sections if item.get('sketch_3d') and item['regions'] > 1]
    if several:
        return _refused(answer, reason='PROFILE_SEVERAL_CONTOURS', profiles=several, part_changed=False,
                        hint='a 3D sketch profile is one closed contour: put each loop in a sketch of its own')
    expected, why = (None, 'guide curves shape the loft') if guide_items else sections_estimate(sections)
    answer['expected_volume_mm3'] = round(expected, 4) if expected else None
    if why:
        answer['estimate_skipped'] = why
    before = ec.solid_state(automation, doc)
    states_before = body_guard.read_states(automation, doc) if guard else None
    # The faults the bodies the loft may change have already (an unmerged boss changes none).
    faults_before = {} if kind == 'boss' and not merge else \
        fault_counts(automation, doc, scope_names or before['names'])
    try:
        feature = build_loft(doc, kind, items, guide_items, _bodies(automation, doc, scope_names), merge, closed)
    except LoftSelectionError as exc:
        return _refused(answer, reason='SELECTION_FAILED', error=f'cannot select {exc}', part_changed=False)
    if feature is None:
        diagnosis = _diagnose(sections, guide_items, why)
        hint = 'SolidWorks made no loft' + (f" ({diagnosis['cause']})" if diagnosis.get('cause') else
                                            ': the profiles may cross each other or twist too far; try sections '
                                            'closer together or guides')
        return _refused(answer, reason='NO_FEATURE', diagnosis=diagnosis, hint=hint, part_changed=False,
                        elapsed_sec=round(time.perf_counter() - started, 3))
    code, warning = helpers.error_code(feature)
    renamed = ec.keep_scope_names(scope_names, before['names'], doc) if scope_names else []
    state = ec.solid_state(automation, doc)
    delta = state['volume_mm3'] - before['volume_mm3']
    added = [item for item in state['names'] if item not in before['names']]
    measured = {'volume_delta_mm3': round(delta, 4), 'bodies': len(state['names'])}
    if expected:
        measured['ratio'] = round((delta if kind == 'boss' else -delta) / expected, 4)
    found = []
    if code and not warning:
        found.append({'check': 'feature_error', 'code': code, 'code_name': error_name(code)})
    elif abs(delta) < ec.NO_CHANGE_MM3:
        found.append({'check': 'no_change'})
    else:
        problem = volume_problem(kind, merge, delta, expected, volume_tolerance)
        if problem:
            found.append(problem)
        result_names = added if kind == 'boss' and not merge else (scope_names or state['names'])
        faults = new_faults(faults_before, fault_counts(automation, doc, result_names), before['names'],
                            state['names'])
        for item in faults:
            listed = helpers.body_faults(item['body'], doc=doc)
            if listed:
                item['first'] = listed[0].get('code_name')
        if faults:
            found.append({'check': 'kernel_faults', 'bodies': faults,
                          'note': 'the loft added kernel faults (IBody2.Check3): body_faults(body) names the faces'})
        if checks['probes'] or checks['volume_delta'] is not None or checks['bodies'] is not None:
            expected_measure, _ = ec.measure(automation, doc, checks, before)
            found += ec.problems(checks, expected_measure)
            measured['probes'] = expected_measure['probes']
        if states_before is not None:
            found += ec.guard_check(states_before, body_guard.read_states(automation, doc), kind, scope_names, merge,
                                    checks['bodies'])
    answer['measured'] = measured
    if found:
        restored = ec.drop(automation, doc, feature, before)
        answer.update(reason=REASONS.get(found[0]['check'], 'CHECK_FAILED'), problems=found,
                      part_changed=not restored, elapsed_sec=round(time.perf_counter() - started, 3))
        if not restored:
            answer.update(reason='ROLLBACK_INCOMPLETE',
                          hint='The rejected loft could not be removed cleanly: check the tree (feature_health)')
        elif any(item['check'] in ('other_bodies', 'new_bodies') for item in found):
            answer['hint'] = 'The loft was deleted again; ' + ec.GUARD_HINT
        else:
            answer['hint'] = 'The loft was deleted again: read problems'
        return _refused(answer)
    feature_name = str(com_get(feature, 'Name'))
    result_body = added[0] if kind == 'boss' and not merge and len(added) == 1 else None
    if name and result_body:
        # A name of its own before the feature is renamed: a body called after its feature takes the name of the
        # next feature that changes it. A refusal is reported, the name read back after the feature took its own.
        body_rename = ec.refused_rename(helpers.rename_body(result_body, name, doc))
        if body_rename:
            answer['body_rename'] = body_rename
    if name:
        feature_name, rename_warning = automation._rename_feature_safe(doc, feature, name)
        if rename_warning:
            answer['rename_warning'] = rename_warning
        if scope_names:
            renamed += ec.keep_scope_names(scope_names, before['names'], doc)
        state = ec.solid_state(automation, doc)
        if result_body:
            result_body = ec.new_body(state['names'], before['names'], result_body)
    passed = ['feature_error'] + (['volume_sections'] if checks_volume(kind, merge, expected) else []) + \
        ['kernel_faults'] + \
        (['guard'] if states_before is not None else []) + \
        (['expect'] if checks['probes'] or checks['volume_delta'] is not None or checks['bodies'] is not None else [])
    answer.update(ok=True, feature=feature_name, volume_delta_mm3=round(delta, 4), bodies=state['names'],
                  **({'result_body': result_body} if result_body else {}),
                  **({'scope_names': renamed} if renamed else {}), checks=passed, part_changed=True,
                  elapsed_sec=round(time.perf_counter() - started, 3))
    return answer


HELPERS = {'loft_checked': loft_checked}
