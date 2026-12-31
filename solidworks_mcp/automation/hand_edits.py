"""What was changed in a part besides its program, read from the whole tree before a delivery.

An edit compares with the record only what it touches while the file is the one the last commit wrote: a large part has
1500 curves, and reading all of them took 14 s of every edit. A part somebody saved since then is compared whole before
its delivery. The delivered files are right, they are the part as it stands; but the program no longer describes it, so
its next edit stops at these changes or takes them back, and that is better known now than then.
"""

from __future__ import annotations

import logging
import re

from ..shape_program import ProgramError

logger = logging.getLogger(__name__)
SHOWN = 12                  # names of one kind in the warning
WORDS = {'added': 'features added', 'removed': 'features removed', 'curves': 'curves changed',
         'lost': 'objects replaced', 'parameters': 'parameters changed'}


def curve_differs(doc, curve):
    """Whether an equation curve of the part no longer has the equations the record of the program gives it."""
    from .com_utils import typed
    from .shape_parametric import restore
    params = typed(restore(doc, curve['persistent_id']), 'ISketchSpline').GetEquationParameters2()
    expected = curve['xyz'][:2] + ([curve['xyz'][2]] if curve['mode'] == '3d' else [''])
    return not params[0] or list(params[1:4]) != expected


def differing(automation, doc, curves):
    """(sketch, 'curves' or 'lost') of every recorded curve the part no longer has as the record gives it. An outline of
    plain lines is compared whole, with one read of its sketch."""
    from . import plain_lines
    from ..plain_outlines import by_sketch, is_line
    for name, members in by_sketch(curves).items():
        try:
            if plain_lines.changed(automation, doc, name, members):
                yield name, 'curves'
        except ProgramError:
            yield name, 'lost'
    for curve in curves:
        if is_line(curve):
            continue
        try:
            if curve_differs(doc, curve):
                yield curve['sketch'], 'curves'
        except ProgramError:                        # the persistent id answers nothing: another object of that name
            yield curve['sketch'], 'lost'


def value_of(equation):
    """The number on the right of a global variable ('"size" = 20mm'), None for a formula."""
    found = re.fullmatch(r'\s*([-+]?[0-9.]+(?:[eE][-+]?[0-9]+)?)\s*(?:mm)?\s*', str(equation).split('=', 1)[-1])
    return float(found.group(1)) if found else None


def parameter_changes(doc, record):
    """The parameters of the program whose global variable has another value in the part: 'size: 20 in the program,
    25 in the part'."""
    from .com_utils import com_get, typed
    program, bindings = record.get('program') or {}, (record.get('native') or {}).get('parameter_bindings') or {}
    if not bindings:
        return []
    manager = typed(com_get(doc, 'GetEquationMgr'), 'IEquationMgr')
    texts = {}
    for index in range(int(com_get(manager, 'GetCount'))):
        text = str(manager.Equation(index))
        texts.setdefault(text.split('=')[0].strip().strip('"').casefold(), text)
    found = []
    for name, declared in (program.get('parameters') or {}).items():
        if name not in bindings or not isinstance(declared, dict) or 'value' not in declared:
            continue
        text = texts.get(str(bindings[name].get('native_name', name)).casefold())
        there, wanted = value_of(text) if text else None, float(declared['value'])
        if text is None:
            found.append(f'{name}: not in the part any more')
        elif there is None or abs(there - wanted) > 1e-9 * max(1., abs(wanted)):
            shown = text.split('=', 1)[-1].strip() if there is None else f'{there:g}'
            found.append(f'{name}: {wanted:g} in the program, {shown} in the part')
    return found


def compared(automation, doc, record):
    """{added, removed, curves, lost, parameters}: names; without the kinds nothing differs in."""
    from .shape_folders import tree_inventory
    from .shape_parametric import feature_inventory, restore
    native = record.get('native') or {}
    current = tree_inventory(feature_inventory(automation, doc))
    expected = tree_inventory(native.get('feature_inventory'))
    removed = expected.keys() - current.keys()
    found = {'added': sorted(current.keys() - expected.keys()), 'removed': sorted(removed), 'curves': [], 'lost': []}
    for sketch, kind in differing(automation, doc, [curve for curve in native.get('curves') or []
                                                    if curve['sketch'] not in removed]):
        found[kind].append(sketch)
    for name, reference in (native.get('feature_refs') or {}).items():
        if name in removed:
            continue
        try:
            restore(doc, reference)
        except ProgramError:
            found['lost'].append(name)
    found['parameters'] = parameter_changes(doc, record)
    return {kind: sorted(set(names)) for kind, names in found.items() if names}


def warning_of(changes):
    """The warning PART_CHANGED_BY_HAND of the changes, None without any."""
    if not changes:
        return None
    parts = []
    for kind, names in changes.items():
        shown = ', '.join(names[:3]) + (f' and {len(names) - 3} more' if len(names) > 3 else '')
        words = WORDS[kind] if len(names) > 1 else WORDS[kind].replace('s ', ' ', 1)
        parts.append(f'{len(names)} {words} ({shown})')
    return {'code': 'PART_CHANGED_BY_HAND', 'message': 'The part differs from its shape program: ' + '; '.join(parts) +
            '. The files are the part as it stands; the next edit of the program stops at these changes or takes them '
            "back. Put them into the program, or take the part back with mode='revert'",
            **{kind: names[:SHOWN] for kind, names in changes.items()}}


def before_delivery(automation, doc, path, checksum, record):
    """[PART_CHANGED_BY_HAND] of a part of a program that was saved since the last commit of this server; [] for one
    whose file is byte for byte the committed one, without reading its tree. Never fails the delivery."""
    from .com_utils import read_scope
    from .revision_state import committed_bytes
    if not (record or {}).get('native') or committed_bytes(path, checksum):
        return []
    try:
        with read_scope(automation):
            told = warning_of(compared(automation, doc, record))
    except Exception as exc:
        logger.warning('The tree was not compared with the program: %s: %s', type(exc).__name__, exc)
        return []
    return [told] if told else []
