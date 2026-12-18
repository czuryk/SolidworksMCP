"""Stable identities, acceptance and ordering of shape warnings; pure and COM-free.

Every warning gets a warning_id made of its code, its component, its target and, where one
applies, the plane or side: the same harmless NEAR_COINCIDENT_CUT keeps its id from one analyze
to the next, so it can be accepted once (accept_warnings=[ids] in the call, or
model.accept_warning(code, component=..., min_gap_mm=...) in the program) and stops hiding a new
one. Warnings absent from the previous revision of the part are marked new and come first.
"""

from __future__ import annotations

ACCEPT_KEYS = {'code', 'component', 'min_gap_mm', 'warning_id', 'reason'}


def _axis(vector):
    """'+X' style dominant direction of a vector, or ''."""
    if not isinstance(vector, (list, tuple)) or len(vector) != 3:
        return ''
    index = max(range(3), key=lambda i: abs(vector[i]))
    return ('+' if vector[index] >= 0 else '-') + 'XYZ'[index]


def warning_id(warning):
    """Code, component, target and plane or side of a warning: stable while the geometry moves a little."""
    code = str(warning.get('code') or 'WARNING')
    component = warning.get('component') or warning.get('body') or ''
    if code == 'COPLANAR_UNION_CONTACT':
        target = '+'.join(sorted(warning.get('components') or []))
    else:
        target = (warning.get('target_component') or warning.get('mask') or warning.get('host') or
                  ('+'.join(warning['components']) if isinstance(warning.get('components'), list) and
                   code != 'NATIVE_BODY_INVALID' else '') or '')
    where = ''
    if code == 'NEAR_COINCIDENT_CUT':
        where = warning.get('normal_axis') or ''
    elif code in {'NATIVE_EXTENT_DISAGREES'}:
        where = f"{warning.get('axis', '')}{warning.get('side', '')}"
    elif code == 'LOFT_STEEP_SECTIONS' or code == 'TUBE_BEND_TOO_TIGHT':
        where = '-'.join(str(v) for v in (warning.get('stations') or warning.get('between_points') or []))
    elif code == 'COPLANAR_UNION_CONTACT':
        where = '|'.join(warning.get('planes') or [warning.get('plane') or ''])
    elif code == 'BRANCH_FIXED_AT_BUILD':
        # H-21: no component; the parameters of the comparison tell branches apart (MCP check of 6.46.0rc58: every
        # branch had the id 'BRANCH_FIXED_AT_BUILD:'). Not the line: it moves with every edit above it.
        where = '+'.join(sorted(str(name) for name in warning.get('parameters') or []))
    parts = [code, str(component)]
    if target:
        parts.append(str(target))
    if where:
        parts.append(str(where))
    return ':'.join(parts)


def validate_accept(value):
    """accept_warnings of a call: a list of warning ids or {code, component, min_gap_mm} rules."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 256:
        from .shape_program import ProgramError
        raise ProgramError('INVALID_ARGUMENT', 'accept_warnings is a list of warning ids or rules')
    rules = []
    for item in value:
        if isinstance(item, str) and item:
            rules.append({'warning_id': item})
        elif isinstance(item, dict) and item and set(item) <= ACCEPT_KEYS and isinstance(item.get('code', ''), str):
            rules.append(dict(item))
        else:
            from .shape_program import ProgramError
            raise ProgramError('INVALID_ARGUMENT',
                               'accept_warnings items are warning ids or {code, component, min_gap_mm, warning_id}')
    return rules


def accepted_by(warning, rules):
    """The first rule that accepts a warning, or None."""
    for rule in rules:
        if rule.get('warning_id') and rule['warning_id'] != warning.get('warning_id'):
            continue
        if rule.get('code') and rule['code'] != warning.get('code'):
            continue
        if rule.get('component') and rule['component'] not in (warning.get('component'), warning.get('body'),
                                                               warning.get('target_component')):
            continue
        if rule.get('min_gap_mm') is not None:
            gap = warning.get('gap_mm')
            if not isinstance(gap, (int, float)) or gap < float(rule['min_gap_mm']):
                continue
        return rule
    return None


def _order(warning):
    size = warning.get('gap_mm')
    if size is None:
        size = warning.get('delta_mm')
    return (0 if warning.get('new') else 1, float(size) if isinstance(size, (int, float)) else float('inf'),
            str(warning.get('code')))


def finalize(warnings, program=None, accept=None, previous=None):
    """Identify, accept, mark new and order warnings in place of the list given.

    program: compiled program (its accepted_warnings rules apply); accept: rules of the call;
    previous: warning ids of the previous revision, or None when there is none to compare with.
    Returns (warnings kept, [ids accepted]).
    """
    rules = list((program or {}).get('accepted_warnings') or []) + validate_accept(accept)
    kept, accepted, seen = [], [], set()
    for warning in warnings or []:
        if not isinstance(warning, dict):
            continue
        warning.setdefault('warning_id', warning_id(warning))
        if warning['warning_id'] in seen and warning.get('code') not in {'NATIVE_BODY_INVALID'}:
            continue
        seen.add(warning['warning_id'])
        rule = accepted_by(warning, rules) if rules else None
        if rule is not None:
            accepted.append(warning['warning_id'])
            continue
        if previous is not None:
            warning['new'] = warning['warning_id'] not in set(previous)
        kept.append(warning)
    kept.sort(key=_order)
    return kept, accepted


def ids(warnings):
    return sorted({w.get('warning_id') or warning_id(w) for w in warnings or [] if isinstance(w, dict)})
