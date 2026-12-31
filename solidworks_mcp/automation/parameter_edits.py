"""Parameters an edit takes out of a part.

A program that no longer declared a parameter was refused with PARAMETER_SCHEMA_CHANGE, so a parameter nobody used had to
stay in the program for good. Its global variable and the equation of its driving dimension are deleted now. The line of the
parameter sketch stays with its last value: nothing in the part refers to it any more.
"""

from __future__ import annotations

from ..shape_program import ProgramError
from .com_utils import com_get, typed


def removed_names(bindings, program):
    """Parameters the part has and the program no longer declares."""
    return [name for name in bindings if name not in program['parameters']]


def block_name(native, added):
    """The sketch of the parameters an edit adds: ShapeParameters_<first name>, numbered when the part has kept a sketch
    of that name (a parameter that was taken out and comes back). SolidWorks does not tell capitals from small letters."""
    if not added:
        return None
    taken = {str(name).casefold() for name in native.get('support_features') or []}
    taken |= {str(name).casefold() for name in native.get('feature_inventory') or {}}
    name, number = 'ShapeParameters_' + added[0], 2
    block = name
    while block.casefold() in taken:
        block, number = f'{name}_{number}', number + 1
    return block


def users_of(texts, native_name, own):
    """The equations, apart from those numbered own, whose right side names a global variable."""
    quoted = f'"{native_name}"'.casefold()
    return [text for index, text in enumerate(texts)
            if index not in own and quoted in text.split('=', 1)[-1].casefold()]


def drop_parameters(doc, native, names):
    """Delete the global variable of every parameter of names and the equation of its dimension, and take both out of the
    record. PARAMETER_IN_USE, before anything changes, when an equation made by hand names the variable."""
    if not names:
        return []
    manager = typed(com_get(doc, 'GetEquationMgr'), 'IEquationMgr')
    texts = [str(manager.Equation(index)) for index in range(int(com_get(manager, 'GetCount')))]
    places = {text.split('=')[0].strip().strip('"').casefold(): index for index, text in enumerate(texts)}
    bindings, equations = native['parameter_bindings'], native['dimension_equations']
    found, used = {}, {}
    for name in names:
        native_name = bindings[name].get('native_name', name)
        own = [places.get(key.casefold()) for key in (native_name, bindings[name]['dimension'])]
        if None in own:
            raise ProgramError('NATIVE_MAPPING_STALE', f'The equation of the parameter {name} is not in the part: it was '
                               'changed outside the program', parameter=name)
        users = users_of(texts, native_name, own)
        if users:
            used[name] = users[:8]
        found[name] = own
    if used:
        raise ProgramError('PARAMETER_IN_USE', 'Equations made outside the program use ' + ', '.join(used) + ', which the '
                           'program no longer declares: keep the parameter or change them first', equations=used)
    for index in sorted((index for own in found.values() for index in own), reverse=True):
        if manager.Delete(index) < 0:
            raise ProgramError('NATIVE_DELETE_FAILED', 'Cannot remove the equation of a parameter: ' + texts[index])
    for name in names:
        equations.pop(bindings[name]['dimension'], None)
        del bindings[name]
    return list(names)
