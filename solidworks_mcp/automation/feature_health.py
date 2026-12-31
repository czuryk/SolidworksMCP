"""Health of the feature tree in one call.

IModelDocExtension.GetWhatsWrong lists every feature with an error or a warning in one COM call,
whatever the size of the tree. Measured on SW2026 SP2.1 (6.36): when a feature is deleted and its
dependents stay, they are on that list at once, before any rebuild.

End-condition references of extrudes ("up to body", "up to surface", "offset from surface", "up to
vertex") can only be read after AccessSelections: without it GetEndConditionReference answers
(None, <type>) for a healthy feature too. That is what the car body session read as an empty "up to
body" reference. AccessSelections rolls the model back to the feature, so the references are read
only on request (end_refs=True) and timed.
"""

from __future__ import annotations

import logging
import time

from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed
from .feature_index import first_of_each, tree_entries

logger = logging.getLogger(__name__)

# swEndConditions_e values that need a reference entity (swconst.tlb).
REFERENCE_CONDITIONS = {3: 'up_to_vertex', 4: 'up_to_surface', 5: 'offset_from_surface', 7: 'up_to_body'}
# GetTypeName2 of features whose definition is IExtrudeFeatureData2 ("ICE" is what SW2026 reports
# for many API-made extrudes).
EXTRUDE_TYPES = {'Extrusion', 'ICE', 'Cut', 'Boss', 'BossThin', 'CutThin'}
SKETCH_TYPES = {'ProfileFeature', '3DProfileFeature'}
SW_DANGLING = 1          # swSketchRelationFilterType_e.swDangling
LISTED = 24              # entries of a list in an answer; the counts are always complete

_ERROR_NAMES = None


def wrap(obj):
    """A dispatch wrapper for the raw PyIDispatch items of a typed VARIANT array."""
    if obj is None:
        return None
    if type(obj).__name__ == 'PyIDispatch':
        import win32com.client
        return win32com.client.Dispatch(obj)
    return obj


def native(obj, interface):
    """The typed interface of a COM object (methods with out-parameters need it), else the object."""
    if obj is None:
        return None
    return typed(obj, interface) or obj


def name_of(obj):
    obj = wrap(obj)
    if obj is None:
        return None
    try:
        value = com_get(obj, 'Name', default=None)
        if value:
            return str(value)
    except Exception:
        pass
    try:
        body = com_get(obj, 'GetBody', default=None)
        if body is not None:
            return 'face of ' + str(com_get(body, 'Name'))
    except Exception:
        pass
    return None


def error_name(code):
    """swFeatureError_e name of an error code, or None."""
    global _ERROR_NAMES
    if _ERROR_NAMES is None:
        names = {}
        try:
            from .com_utils import get_constants_module
            module = get_constants_module()
            table = getattr(getattr(module, 'constants', None), '__dict__', {}) if module is not None else {}
            for name, value in table.items():
                if name.startswith('swFeatureError') and isinstance(value, int):
                    names.setdefault(value, name)
        except Exception as exc:
            logger.debug('swFeatureError_e names unavailable: %s', exc)
        _ERROR_NAMES = names
    return _ERROR_NAMES.get(int(code))


def issue(feature, code, warning, kind=None):
    item = {'feature': feature, 'code': int(code), 'warning': bool(warning)}
    if kind:
        item['type'] = kind
    named = error_name(code)
    if named:
        item['code_name'] = named
    return item


def whats_wrong(automation, doc):
    """[{feature, code, code_name, warning, type}] of the whole tree, in tree order."""
    extension = native(com_get(doc, 'Extension', default=None), 'IModelDocExtension')
    if extension is not None and hasattr(extension, 'GetWhatsWrong'):
        try:
            count = int(extension.GetWhatsWrongCount() or 0)
            answer = extension.GetWhatsWrong() if count else (True, (), (), ())
        except Exception as exc:
            logger.info("GetWhatsWrong unavailable, reading every feature: %s", exc)
            answer = None
        if isinstance(answer, tuple) and len(answer) == 4:
            _, features, codes, warnings = answer
            found = []
            for feature, code, warning in zip(features or [], codes or [], warnings or []):
                feature = wrap(feature)
                found.append(issue(name_of(feature), code, warning,
                                   str(com_get(feature, 'GetTypeName2', default='') or '') or None))
            return found
    # Without What's Wrong every feature reports its own code (an absorbed sketch once).
    return [issue(entry.name, entry.error[0], entry.error[1], entry.type or None)
            for entry in first_of_each(tree_entries(automation, doc, errors=True)) if entry.error[0]]


def tree(automation, doc, include_sub=False, keep=False):
    """([(name, feature, type)] of the top-level features in tree order, {top-level name: [(name, feature, type)] of
    its sub-features} when include_sub). With keep the features are the COM objects of feature_index.tree_entries
    (wrap() one for com_get; drop them inside a read_scope), else None."""
    items, subs = [], {}
    entries = tree_entries(automation, doc, include_sub=include_sub, keep=keep)
    for entry in entries:
        if entry.parent is None:
            items.append((entry.name, entry.feature, entry.type))
        else:
            subs.setdefault(entries[entry.parent].name, []).append((entry.name, entry.feature, entry.type))
    return items, subs


def select_scope(items, scope):
    """The (name, feature, type) items a scope covers and the requested names that do not exist."""
    if not scope or scope == 'all':
        return items, []
    if not isinstance(scope, dict) or set(scope) - {'names', 'after'} or len(scope) != 1:
        raise ProgramError('INVALID_ARGUMENT', 'scope is "all", {"after": "<feature>"} or {"names": ["<feature>", ...]}')
    if 'after' in scope:
        names = [name for name, _, _ in items]
        if scope['after'] not in names:
            raise ProgramError('FEATURE_NOT_FOUND', f"No feature {scope['after']!r} at the top of the tree",
                               feature=scope['after'])
        return items[names.index(scope['after']) + 1:], []
    wanted = scope['names']
    if not isinstance(wanted, list) or not wanted or not all(isinstance(item, str) for item in wanted):
        raise ProgramError('INVALID_ARGUMENT', 'scope.names is a list of feature names')
    known = {name for name, _, _ in items}
    return [item for item in items if item[0] in set(wanted)], [name for name in wanted if name not in known]


def reference_conditions(feature):
    """(extrude data, [(forward, end condition)]) of the ends that need a reference; cheap reads."""
    data = native(com_get(feature, 'GetDefinition', default=None), 'IExtrudeFeatureData2')
    if data is None or not hasattr(data, 'GetEndCondition'):
        return None, []
    wanted = []
    for forward in (True, False):
        if not forward and not bool(com_get(data, 'BothDirections', default=False)):
            continue
        condition = int(data.GetEndCondition(forward))
        if condition in REFERENCE_CONDITIONS:
            wanted.append((forward, condition))
    return data, wanted


def end_condition_refs(doc, feature, conditions=None):
    """[{direction, end_condition, reference}] of an extrude whose end needs a reference entity.

    AccessSelections is called only when an end condition needs a reference; the selection
    access is always released.
    """
    data, wanted = conditions or reference_conditions(feature)
    if not wanted:
        return []
    found = []
    if not data.AccessSelections(doc, None):
        return [{'direction': 'forward' if forward else 'reverse', 'end_condition': REFERENCE_CONDITIONS[condition],
                 'reference': None, 'readable': False} for forward, condition in wanted]
    try:
        for forward, condition in wanted:
            answer = data.GetEndConditionReference(forward)
            reference = answer[0] if isinstance(answer, tuple) else answer
            found.append({'direction': 'forward' if forward else 'reverse',
                          'end_condition': REFERENCE_CONDITIONS[condition],
                          'reference': name_of(reference)})
    finally:
        data.ReleaseSelectionAccess()
    return found


def dangling_relations(feature):
    """Number of dangling relations of a sketch feature (converted edges whose source is gone)."""
    sketch = native(com_get(feature, 'GetSpecificFeature2', default=None), 'ISketch')
    manager = com_get(sketch, 'RelationManager', default=None) if sketch is not None else None
    if manager is None:
        return 0
    return int(native(manager, 'ISketchRelationManager').GetRelationsCount(SW_DANGLING) or 0)


def body_names(automation, doc):
    try:
        return sorted(str(com_get(body, 'Name')) for body in automation._get_solid_bodies(doc) or [])
    except Exception:
        return []


def limited(items):
    return items[:LISTED]


def feature_health(automation, doc, scope=None, rebuild=False, end_refs=False, sketch_relations=False,
                   bodies_before=None, end_refs_limit=8, bodies=False):
    """One report of the tree: errors and warnings, broken references, bodies; bodies=True adds the kernel check of
    every solid body (R7: kernel_faults). An assembly gets the section assembly instead of bodies: its components and
    mates (assembly_reading.assembly_health)."""
    end_refs_limit = max(1, int(end_refs_limit or 8))
    bodies_wanted = bool(bodies)
    started = time.perf_counter()
    timings = {}
    # ForceRebuild3 and AccessSelections set the save flag of a clean part (measured on SW2026).
    dirty_before = bool(com_get(doc, 'GetSaveFlag', default=False))
    if rebuild:
        from .rebuild_dialogs import rebuild_dialogs_suppressed
        mark = time.perf_counter()
        with rebuild_dialogs_suppressed(automation):
            doc.ForceRebuild3(False)
        timings['rebuild_ms'] = round((time.perf_counter() - mark) * 1000)
    with read_scope(automation):
        mark = time.perf_counter()
        problems = whats_wrong(automation, doc)
        timings['whats_wrong_ms'] = round((time.perf_counter() - mark) * 1000)
        scoped = bool(scope) and scope != 'all'
        items, unknown, subs = [], [], {}
        if scoped or end_refs or sketch_relations:
            everything, subs = tree(automation, doc, include_sub=scoped or sketch_relations,
                                    keep=end_refs or sketch_relations)
            items, unknown = select_scope(everything, scope) if scoped else (everything, [])
            del everything
        if scoped:
            covered = {name for name, _, _ in items}
            # Sub-features (absorbed sketches) belong to the scope of their feature.
            for name, _, _ in items:
                covered.update(sub_name for sub_name, _, _ in subs.get(name, ()))
            problems = [item for item in problems if item['feature'] in covered]
        missing, dangling, checked_refs, skipped_refs = [], [], 0, []
        if end_refs:
            from .rebuild_dialogs import rebuild_dialogs_suppressed
            mark = time.perf_counter()
            # Each read rolls the model back to the feature and rebuilds forward (0.2 s on a small
            # part, 10 s per extrude on the 862-feature car body), so at most end_refs_limit
            # extrudes are read, the last ones of the scope first. The roll forward on a broken
            # tree opened What's Wrong (measured): the dialogs stay suppressed here too.
            candidates = [item for item in items if item[2] in EXTRUDE_TYPES]
            with rebuild_dialogs_suppressed(automation):
                for name, feature, kind in reversed(candidates):
                    try:
                        feature = wrap(feature)
                        conditions = reference_conditions(feature)
                        if not conditions[1]:
                            continue
                        if checked_refs >= end_refs_limit:
                            skipped_refs.append(name)
                            continue
                        refs = end_condition_refs(doc, feature, conditions)
                    except Exception as exc:
                        logger.info('End-condition references of %s unreadable: %s', name, exc)
                        continue
                    checked_refs += bool(refs)
                    for ref in refs:
                        if ref.get('reference') is None:
                            missing.append({'feature': name, 'kind': 'end_condition', **ref})
            missing.reverse()
            timings['end_refs_ms'] = round((time.perf_counter() - mark) * 1000)
        if sketch_relations:
            mark = time.perf_counter()
            read = set()
            for name, feature, kind in items:
                # An absorbed sketch is a top-level feature and a sub-feature of its feature: it is read once.
                for sketch_name, sketch, sketch_kind in [(name, feature, kind)] + subs.get(name, []):
                    if sketch_kind not in SKETCH_TYPES or sketch_name in read:
                        continue
                    read.add(sketch_name)
                    try:
                        count = dangling_relations(wrap(sketch))
                    except Exception as exc:
                        logger.info('Relations of %s unreadable: %s', sketch_name, exc)
                        continue
                    if count:
                        dangling.append({'feature': sketch_name, 'kind': 'dangling_relations', 'count': count})
            timings['sketch_relations_ms'] = round((time.perf_counter() - mark) * 1000)
        feature_count = int(com_get(doc, 'GetFeatureCount', default=0) or 0)
        kernel, kernel_unreadable = None, []
        from .assembly_reading import assembly_health, is_assembly
        assembly = is_assembly(doc)
        if bodies and not assembly:
            from .model_inspection import kernel_fault_brief
            mark = time.perf_counter()
            kernel = kernel_fault_brief(automation, doc, unreadable=kernel_unreadable)
            timings['kernel_ms'] = round((time.perf_counter() - mark) * 1000)
        if assembly:
            # An assembly has components and mates, not bodies of its own.
            mark = time.perf_counter()
            assembly = assembly_health(automation, doc)
            timings['assembly_ms'] = round((time.perf_counter() - mark) * 1000)
        bodies = [] if assembly else body_names(automation, doc)
        scope_size = len(items)
        # The COM objects of the walk are released here, inside the scope: outside it every release is a
        # cross-process call (3.6 s for 819 features).
        items = subs = candidates = feature = sketch = None
    errors = [item for item in problems if not item['warning']]
    warnings = [item for item in problems if item['warning']]
    new, first = remember_problems(_document_name(automation, doc), problems, complete=not scoped)
    new_errors = [item for item in new if not item['warning']]
    new_warnings = [item for item in new if item['warning']]
    # R6: healthy only without errors, missing references and warnings this server has not reported before.
    report = {'healthy': not errors and not missing and not new_warnings,
              'error_count': len(errors), 'warning_count': len(warnings), 'new_count': len(new),
              'errors': limited(errors), 'warnings': limited(warnings),
              'missing_refs': limited(missing + dangling),
              'feature_count': feature_count}
    if assembly:
        report['assembly'] = assembly
        if not assembly['healthy']:
            report['healthy'] = False
        if kernel is None and bodies_wanted:
            report['assembly']['kernel_check'] = ('bodies=true checks the bodies of a part: call feature_health '
                                                  'with the document_path of a component part')
    else:
        report['bodies'] = {'count': len(bodies), 'names': limited(bodies)}
    if kernel is not None:
        report['kernel_faults'] = kernel
        if kernel:
            report['healthy'] = False
        if kernel_unreadable:
            # Not checked (Check3 unreadable): named, neither sound nor faulty.
            report['kernel_unreadable'] = limited(kernel_unreadable)
    if new_errors:
        report['new_errors'] = limited(new_errors)
    if new_warnings:
        report['new_warnings'] = limited(new_warnings)
    if first and new:
        report['first_report'] = ('The first report of this part in this server process: every problem counts '
                                  'as new')
    if scoped:
        report['scope'] = {'features': scope_size, **({'unknown': unknown} if unknown else {})}
    if end_refs:
        report['end_refs_checked'] = checked_refs
        if skipped_refs:
            # Extrudes with a reference end beyond the limit (the earliest in the tree).
            report['end_refs_not_checked'] = {'count': len(skipped_refs), 'features': limited(skipped_refs[::-1]),
                                              'hint': 'scope={"names": [...]} or a higher end_refs_limit '
                                                      'reads them (each costs a rollback and a rebuild)'}
    if bodies_before is not None and 'bodies' in report:
        before = set(bodies_before)
        report['bodies'].update(added=sorted(set(bodies) - before), removed=sorted(before - set(bodies)))
    if rebuild:
        report['rebuilt'] = True
    if (rebuild or checked_refs) and not dirty_before and bool(com_get(doc, 'GetSaveFlag', default=False)):
        # The part reads as changed although no feature changed: say so before a later call
        # refuses it as unsaved (restore_checkpoint, keyed mutations) or copies it by SaveAs.
        report['document_dirty'] = True
        report['dirtied_by'] = [name for name, used in (('rebuild', rebuild), ('end_refs', checked_refs)) if used]
        report['dirty_note'] = ('SolidWorks set the save flag after the rebuild or rollback; no feature changed. '
                                'save_document clears it')
    report['timings_ms'] = {**timings, 'total': round((time.perf_counter() - started) * 1000)}
    return report


# The errors and warnings this server process has reported for each document, so an answer can
# name what is new. delete_features answered "healthy" with a warning it did not name, and feature_health "healthy"
# with three Move/Mirror warnings while the wheel discs lay at the origin (car body).
_SEEN = {}
SEEN_DOCUMENTS = 64


def _problem_key(item):
    return (item.get('feature'), int(item.get('code') or 0), bool(item.get('warning')))


def _document_name(automation, doc):
    try:
        return str(automation._get_doc_path(doc) or automation._get_doc_title(doc) or '')
    except Exception:
        return ''


def remember_problems(document, problems, complete=True):
    """(new problems, first report) against what was reported for the document before; complete=False (a scoped
    report) only adds to what is known. The first report of a document in this process counts every problem new."""
    current = {_problem_key(item) for item in problems}
    seen = _SEEN.get(document)
    new = current if seen is None else current - seen
    _SEEN.pop(document, None)
    _SEEN[document] = current if (complete or seen is None) else (seen | current)
    while len(_SEEN) > SEEN_DOCUMENTS:
        _SEEN.pop(next(iter(_SEEN)))
    return [item for item in problems if _problem_key(item) in new], seen is None


def seed_problems(automation, doc):
    """Read the problems of a document once before a change (What's Wrong, about 0.1 s), so the report after it
    names only what the change brought; True when they were read now."""
    document = _document_name(automation, doc)
    if not document or document in _SEEN:
        return False
    try:
        with read_scope(automation):
            problems = whats_wrong(automation, doc)
    except Exception as exc:
        logger.info('Problems before the change unreadable: %s', exc)
        return False
    remember_problems(document, problems)
    return True


def forget_problems(document=None):
    """Drop what is known about one document (or all)."""
    if document is None:
        _SEEN.clear()
    else:
        _SEEN.pop(document, None)


def summary(report):
    """The few lines of a health report that go into other answers."""
    brief = {'healthy': report['healthy'], 'error_count': report['error_count'],
             'warning_count': report['warning_count'], 'new_count': report.get('new_count', 0)}
    if report['errors']:
        brief['errors'] = [{key: item[key] for key in ('feature', 'code', 'code_name') if key in item}
                           for item in report['errors'][:8]]
    for key in ('new_errors', 'new_warnings'):
        if report.get(key):
            brief[key] = [{name: item[name] for name in ('feature', 'code', 'code_name') if name in item}
                          for item in report[key][:8]]
    if report['missing_refs']:
        brief['missing_refs'] = report['missing_refs'][:8]
    problems = {key: value for key, value in (report.get('assembly') or {}).items()
                if key in ('missing_files', 'over_defined', 'no_solution', 'mates_with_errors') and value}
    if problems:
        brief['assembly'] = problems
    return brief


def describe_new(report, limit=4):
    """'1 new warning: SK_CHROME_L (swFeatureErrorSketchPlaneMissing)' of a report or summary; '' without new ones."""
    parts = []
    for key, label in (('new_errors', 'error'), ('new_warnings', 'warning')):
        items = report.get(key) or []
        if items:
            names = ', '.join(f"{item.get('feature') or '?'} ({item.get('code_name', item.get('code'))})"
                              for item in items[:limit])
            parts.append(f"{len(items)} new {label}{'s' if len(items) != 1 else ''}: {names}")
    return '; '.join(parts)


def message(report):
    if report.get('assembly'):
        from .assembly_reading import assembly_message
        status = 'healthy' if report['healthy'] and not report['warning_count'] else 'not healthy'
        parts = [assembly_message(report['assembly'])]
        novel = describe_new(report)
        if novel:
            parts.insert(0, novel)
        if report['error_count']:
            parts.append(f"{report['error_count']} feature(s) with errors (" +
                         ', '.join(item['feature'] or '?' for item in report['errors'][:4]) + ')')
        if report['warning_count']:
            parts.append(f"{report['warning_count']} warning(s)")
        return f'Assembly {status}: ' + '; '.join(parts)
    if report['healthy'] and not report['warning_count']:
        return f"Feature tree healthy: {report['feature_count']} features, {report['bodies']['count']} bodies"
    parts = []
    novel = describe_new(report)
    if novel:
        parts.append(novel)
    if report['error_count']:
        first = ', '.join(item['feature'] or '?' for item in report['errors'][:4])
        parts.append(f"{report['error_count']} feature(s) with errors ({first})")
    if report['missing_refs']:
        parts.append(f"{len(report['missing_refs'])} missing reference(s)")
    if report.get('kernel_faults'):
        parts.append('kernel faults in ' + ', '.join(f"{item['body']} ({item['count']})"
                                                     for item in report['kernel_faults'][:4]))
    if report['warning_count']:
        parts.append(f"{report['warning_count']} warning(s)")
    return 'Feature tree: ' + '; '.join(parts)


class FeatureHealthOperations:
    """feature_health (expert tool)."""

    def feature_health(self, document_path=None, scope=None, rebuild=False, end_refs=False, sketch_relations=False,
                       end_refs_limit=8, bodies=False, parts=False):
        try:
            if document_path is not None:
                if not isinstance(document_path, str):
                    raise ProgramError('INVALID_PATH', 'document_path must be an absolute path of a part')
                from .shape_observation import activate_target
                activate_target(self, document_path)
            doc, error = self.get_active_doc()
            if error:
                return error
            every_part = None
            if parts:
                # The parts first, so a rebuild of them is in the state read below.
                from .assembly_parts_state import parts_health
                from .assembly_reading import is_assembly
                if not is_assembly(doc):
                    raise ProgramError('ASSEMBLY_REQUIRED', 'parts=true reads every part of an assembly; without it '
                                       'feature_health reads this part')
                every_part = parts_health(self, doc, bool(rebuild))
            report = feature_health(self, doc, scope, bool(rebuild), bool(end_refs), bool(sketch_relations),
                                    end_refs_limit=end_refs_limit, bodies=bool(bodies))
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
        said = message(report)
        if every_part is not None:
            from .assembly_parts_state import parts_message
            report['parts'] = every_part
            report['healthy'] = report['healthy'] and every_part['healthy']
            said += '; ' + parts_message(every_part)
        return self._result(True, said, data=report)
