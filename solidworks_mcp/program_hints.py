"""What a misspelt name in a program should have been; COM-free.

A Python error of a program named its line only ("'Checks' object has no attribute 'seated'", "unexpected keyword
argument 'min_clearance_mm'"), while a wrong argument of a tool was answered with the right ones. The names and the
arguments that exist stand in the classes the program works with, so the error gives them.
"""

from __future__ import annotations

import difflib
import inspect
import re

LISTED = 24                 # names given when none is near the wrong one
INTERNAL = {'compile', 'value', 'cos', 'sin', 'sqrt', 'add_mate', 'add_hinge'}
WRITTEN = {'ShapeProgram': 'model.', 'AssemblyProgram': 'asm.', 'Checks': 'asm.check.', 'Mates': 'asm.mate.'}
# What other CAD scripts call these things.
CALLED = {
    'ShapeProgram': {**dict.fromkeys(('box', 'cube', 'block', 'polygon'), 'prism'), 'cylinder': 'tube', 'sphere': 'ellipsoid',
                     'cone': 'revolve', **dict.fromkeys(('circle', 'rectangle', 'sketch', 'profile'), 'outline'),
                     **dict.fromkeys(('union', 'unite', 'fuse', 'join', 'difference', 'subtract', 'cut', 'intersection',
                                      'intersect'), 'combine'),
                     **dict.fromkeys(('translate', 'rotate', 'move', 'transform'), 'place'), 'round': 'fillet',
                     'bevel': 'chamfer', **dict.fromkeys(('color', 'colour'), 'appearance'),
                     **dict.fromkeys(('array', 'linear_pattern', 'circular_pattern', 'repeat'), 'pattern')},
    'AssemblyProgram': dict.fromkeys(('component', 'add_part', 'add_component', 'insert', 'add'), 'part'),
    'Checks': {**dict.fromkeys(('interference', 'collision', 'overlap'), 'no_interference'),
               **dict.fromkeys(('distance', 'gap'), 'clearance'), 'weight': 'mass', 'tool': 'access', 'wire': 'passage'}}
CALL = re.compile(r"^(?:(\w+)\.)?(\w+)\(\) (?:got an unexpected keyword argument '(\w+)'|missing \d|takes |got multiple values)")


def _ours(item):
    return type(item).__module__.startswith('solidworks_mcp')


def names_of(item):
    """The names a program may use on one of its objects: methods, and objects with methods of their own."""
    return [name for name in dir(item) if not name.startswith('_') and name not in INTERNAL and
            (callable(getattr(type(item), name, None)) or _ours(getattr(item, name, None)))]


def _near(wrong, known, called=None):
    first = (called or {}).get(wrong.lower())
    return [first] if first in known else difflib.get_close_matches(wrong, known, n=3, cutoff=.55)


def _question(names):
    return ': did you mean ' + ' or '.join(names) + '?'


def _attribute(exc, namespace):
    item, wrong = getattr(exc, 'obj', None), str(getattr(exc, 'name', None) or '')
    if not wrong:
        return '', {}
    if isinstance(item, str) or type(item).__name__ == 'Component':
        # body.fillet(...) of other scripts is model.fillet(name, body, ...) here.
        model = next((value for value in namespace.values() if type(value).__name__ == 'ShapeProgram'), None)
        if model is not None:
            close = _near(wrong, names_of(model), CALLED['ShapeProgram'])[:1]
            if close:
                text = close[0] + _signature(getattr(model, close[0]))
                return (f': a component has no methods, write model.{text}',
                        {'did_you_mean': [f'model.{close[0]}'], 'signature': text})
        return '', {}
    if not _ours(item):
        return '', {}
    kind = type(item).__name__
    known, before = names_of(item), WRITTEN.get(kind, '')
    close = [before + name for name in _near(wrong, known, CALLED.get(kind))]
    if close:
        return _question(close), {'did_you_mean': close}
    if len(known) > LISTED:
        return "; model_api_lookup('cheatsheet') lists the constructors", {}
    return (f'; there are {", ".join(known)}' if known else ''), {'allowed': known}


def _signature(function):
    try:
        return str(inspect.signature(function))
    except (TypeError, ValueError):
        return ''


def _call(exc, namespace):
    found = CALL.match(str(exc))
    if not found or not found[1]:
        return '', {}
    kind, name, wrong = found.groups()
    items = [value for value in namespace.values() if _ours(value)]
    items += [getattr(item, other) for item in items for other in ('check', 'mate') if _ours(getattr(item, other, None))]
    item = next((value for value in items if type(value).__name__ == kind and hasattr(value, name)), None)
    if item is None:
        return '', {}
    function = getattr(item, name)
    text = name + _signature(function)
    details = {'signature': text, **({'call': WRITTEN[kind] + name} if kind in WRITTEN else {})}
    close = _near(wrong, [key for key in inspect.signature(function).parameters]) if wrong else []
    if close:
        details['did_you_mean'] = close
    return (_question(close) if close else ':') + ' ' + text, details


def _name(exc, namespace):
    """A constructor written without its model., or a misspelt variable."""
    wrong = str(getattr(exc, 'name', None) or '')
    if not wrong:
        return '', {}
    close = []
    for name, item in namespace.items():
        if _ours(item) and not name.startswith('_'):
            known, called = names_of(item), CALLED.get(type(item).__name__, {})
            close += [f'{name}.{other}' for other in (wrong if wrong in known else called.get(wrong.lower()),) if other in known]
    close += difflib.get_close_matches(wrong, [name for name in namespace if not name.startswith('_')], n=3, cutoff=.7)
    close = list(dict.fromkeys(close))[:3]
    return (_question(close), {'did_you_mean': close}) if close else ('', {})


def _within(exc):
    """The call of the program that an error of the server's own code came from: an argument of a kind it does not take."""
    step = exc.__traceback__
    while step is not None:
        code, local = step.tb_frame.f_code, step.tb_frame.f_locals
        item = local.get(code.co_varnames[0]) if code.co_argcount and 'solidworks_mcp' in code.co_filename else None
        kind, name = type(item).__name__, code.co_name
        if kind in WRITTEN and _ours(item) and name in names_of(item):
            text = name + _signature(getattr(item, name))
            return f'; in {WRITTEN[kind]}{text}', {'signature': text, 'call': WRITTEN[kind] + name}
        step = step.tb_next
    return '', {}


def hint(exc, namespace):
    """(text for the message, details) of a Python error of a program; ('', {}) when nothing can be said."""
    kinds = ((AttributeError, _attribute), (TypeError, _call), (NameError, _name))
    try:
        said = next((ask(exc, namespace) for kind, ask in kinds if isinstance(exc, kind)), ('', {}))
        return said if said[0] else _within(exc)
    except Exception:
        return '', {}           # a hint is a help; the error itself is the answer
