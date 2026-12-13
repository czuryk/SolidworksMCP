"""Colour rules kept in a part: custom properties of the part,
applied again after the tree changes. The rule keys, packing and selector geometry are pure (colour_rules.py).

The rules live in the part itself (McpColourRules and McpColourRulesNNN, like ShapeProgramRecord), so a copy of
the file keeps them; writing them marks the part changed, save_document keeps them with the colours.
"""

from __future__ import annotations

from pathlib import Path

from ..colour_rules import CHUNK_PROPERTY, MAX_CHUNKS, PROPERTY, decode_rules, encode_rules, merge_rules
from ..shape_program import ProgramError
from .com_utils import read_scope


def _manager(doc):
    from .shape_parametric import property_manager
    return property_manager(doc)


def read_rules(doc):
    """The rules kept in the part ([] without any)."""
    manager = _manager(doc)
    header = manager.Get6(PROPERTY, False)[1]
    if not header:
        return []
    return decode_rules(header, lambda i: manager.Get6(CHUNK_PROPERTY.format(i), False)[1])


def write_rules(doc, rules):
    """Keep exactly these rules in the part ([] removes them); the write is read back."""
    manager = _manager(doc)
    old = manager.Get6(PROPERTY, False)[1]
    old_chunks = 0
    if old:
        try:
            import json
            old_chunks = int(json.loads(old).get('chunks', 0))
        except Exception:
            old_chunks = MAX_CHUNKS
    if not rules:
        for i in range(old_chunks):
            manager.Delete2(CHUNK_PROPERTY.format(i))
        if old:
            manager.Delete2(PROPERTY)
        return
    header, chunks = encode_rules(rules)
    for i, chunk in enumerate(chunks):
        manager.Add3(CHUNK_PROPERTY.format(i), 30, chunk, 2)
    for i in range(len(chunks), old_chunks):
        manager.Delete2(CHUNK_PROPERTY.format(i))
    manager.Add3(PROPERTY, 30, header, 2)
    if read_rules(doc) != rules:
        raise ProgramError('COLOUR_RULES_WRITE_FAILED', 'The colour rules did not read back from the part')


def keep_rules(doc, rules):
    """Add validated rules to the ones kept in the part (a label replaces its earlier rule); returns all of them."""
    merged = merge_rules(read_rules(doc), rules)
    write_rules(doc, merged)
    return merged


def body_boxes(automation, doc):
    """{name: (x0, y0, z0, x1, y1, z1) mm or None} of the solid bodies (IBody2.GetBodyBox, one call each)."""
    from .com_utils import com_get
    boxes = {}
    for body in automation._get_solid_bodies(doc) or []:
        box = com_get(body, 'GetBodyBox', default=None)
        boxes[str(com_get(body, 'Name'))] = tuple(float(v) * 1000. for v in list(box)[:6]) if box else None
    return boxes


def _feature_bodies(doc, name):
    """The solid bodies the faces of the feature name lie on (IFeature.GetFaces, IFace2.GetBody)."""
    from .build_helpers import feature
    from .com_utils import com_get
    item = feature(name, doc)
    found = set()
    for face in list(com_get(item, 'GetFaces', default=None) or []) if item is not None else []:
        owner = com_get(face, 'GetBody', default=None)
        if owner is not None:
            found.add(str(com_get(owner, 'Name')))
    return found


def rule_bodies(automation, doc, rules):
    """The solid bodies whose faces these rules can colour, so set_face_colors reads only them (it read every face of
    the part for a rule on 2-39 of them: 58-77 s on the car body). A rule with body takes that body, with feature the
    bodies of that feature's faces, with bbox the bodies whose box meets it, with inside_outline (and no body) the
    bodies under the outline (box_under_outline). None (every body) when a rule has none of these, or names a component
    or region of a shape program."""
    from ..colour_rules import box_meets, box_under_outline, outline_plan
    names, boxes = set(), None
    for rule in rules:
        if 'component' in rule or 'region' in rule:
            return None
        if 'body' in rule:
            names.add(rule['body'])
        elif 'feature' in rule:
            names |= _feature_bodies(doc, rule['feature'])
        elif 'bbox' in rule or 'inside_outline' in rule:
            boxes = boxes if boxes is not None else body_boxes(automation, doc)
            plan = outline_plan(rule['inside_outline']) if 'inside_outline' in rule else None
            for name, box in boxes.items():
                if box is None or (('bbox' not in rule or box_meets(box, rule['bbox'])) and
                                   (plan is None or box_under_outline(box, plan))):
                    names.add(name)
        else:
            return None
    return names


COLOUR_MODES = ('changed', 'all', 'defer')
# Parts whose kept rules a call deferred (colour_rules="defer"), by document key; save_document
# and apply_colour_rules paint them.
_deferred = {}


def defer(document_key, reason):
    _deferred[document_key] = reason


def take_deferred(document_key):
    return _deferred.pop(document_key, None)


def apply_kept(automation, doc, record=None, include_program=True, reason=None, bodies=None):
    """Paint the rules kept in the part again (after the appearance of its program, when asked). None when the
    part keeps no rules; never raises: a failure is part of the answer, not of the operation that triggered it.
    bodies: paint only the faces of these bodies (P2: the bodies the change touched)."""
    from .appearance import paint_faces, program_rules
    try:
        rules = read_rules(doc)
        if not rules:
            return None
        program = program_rules(record) if include_program and record else []
        with read_scope(automation):
            report = paint_faces(automation, doc, record, program + rules, bodies=bodies)
    except Exception as exc:
        return {'error': f'{type(exc).__name__}: {exc}', 'code': getattr(exc, 'code', 'COLOUR_RULES_NOT_APPLIED'),
                **({'reason': reason} if reason else {})}
    summary = {'kept_rules': len(rules), 'faces_painted': report['faces_painted'],
               'faces_total': report['faces_total']}
    if report.get('faces_unchanged'):
        summary['faces_unchanged'] = report['faces_unchanged']
    if bodies is not None:
        summary['bodies'] = report.get('bodies', sorted(set(bodies)))
    for key in ('rules_without_faces', 'inside_outline', 'normal_dir', 'write_failed_count'):
        if report.get(key):
            summary[key] = report[key]
    if reason:
        summary['reason'] = reason
    return summary


def _target_doc(automation, document_path):
    from .shape_observation import activate_target
    if document_path is not None:
        if not isinstance(document_path, str) or not Path(document_path).is_absolute():
            raise ProgramError('INVALID_PATH', 'document_path must be an absolute saved part path')
        activate_target(automation, document_path)
    doc, error = automation.get_active_doc()
    if error:
        raise ProgramError('NO_ACTIVE_DOCUMENT', error.get('message', 'No active document'))
    return doc


class ColourRuleOperations:
    """apply_colour_rules, list_colour_rules and clear_colour_rules (expert tools); set_face_colors keep=true keeps
    rules in the part."""

    def apply_colour_rules(self, document_path=None):
        from .shape_parametric import read_record
        try:
            doc = _target_doc(self, document_path)
            record = read_record(doc)
            summary = apply_kept(self, doc, record)
            # Painted now: a deferral of an earlier call is done.
            take_deferred(str(self._get_doc_path(doc) or self._get_doc_title(doc)))
            if summary is None:
                return self._result(True, 'The part keeps no colour rules: set_face_colors(keep=true) adds them',
                                    data={'kept_rules': 0})
            if summary.get('error'):
                return self._error(summary['code'], summary['error'], details=summary)
            return self._result(True, f"{summary['faces_painted']} of {summary['faces_total']} faces coloured by "
                                      f"{summary['kept_rules']} kept rules; save_document keeps the colours",
                                data=summary)
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=getattr(exc, 'details', {}))

    def list_colour_rules(self, document_path=None):
        try:
            doc = _target_doc(self, document_path)
            rules = read_rules(doc)
            return self._result(True, f'{len(rules)} colour rules kept in the part',
                                data={'kept_rules': len(rules), 'rules': rules})
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=getattr(exc, 'details', {}))

    def clear_colour_rules(self, labels=None, document_path=None):
        try:
            doc = _target_doc(self, document_path)
            rules = read_rules(doc)
            if labels is None:
                kept = []
            else:
                unknown = sorted(set(labels) - {rule.get('label') for rule in rules})
                if unknown:
                    raise ProgramError('UNKNOWN_LABEL', 'No kept colour rule labelled ' + ', '.join(unknown),
                                       labels=unknown, kept_labels=sorted({r['label'] for r in rules if r.get('label')}))
                kept = [rule for rule in rules if rule.get('label') not in set(labels)]
            write_rules(doc, kept)
            return self._result(True, f'{len(rules) - len(kept)} colour rules removed; the face colours stay as '
                                      'they are', data={'removed': len(rules) - len(kept), 'kept_rules': len(kept),
                                                        'document_dirty': True})
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=getattr(exc, 'details', {}))
