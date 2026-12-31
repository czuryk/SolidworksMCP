"""Objects of one answer in their typed interface, without asking every one of them for it.

pywin32 asks each object it wraps for the interface (QueryInterface), a cross-process call of 3 ms, ten times the read
it is made for: 3.7 s of the 6.3 s that the display mesh of a hull of 1177 faces took, twice in every edit of it
(29.12.2026). The untyped wrapper it makes first asks for the type information, 0.7 s more. The objects of one array,
such as the faces of a body, are of one kind. Once an object of that kind answered under its own IDispatch with the
member numbers of the interface, all others are wrapped as they come.
"""

from __future__ import annotations

from .com_utils import com_get, is_rpc_disconnect, typed

# What tells IBody2 from any other interface a body could answer with: names from all over it.
BODY_MEMBERS = ('Name', 'GetFaces', 'GetMassProperties', 'GetBodyBox', 'Select2', 'HideBody', 'GetFaceCount', 'Visible',
                'Check3')
SOLID, SHEET = 0, 1         # swBodyType_e.swSolidBody, swSheetBody

_kinds = {}                 # (interface, members) -> the generated class, once an object of that kind has passed


def _dispatch(item):
    """The IDispatch pointer an object came with, or None (a test double)."""
    raw = item if type(item).__name__ == 'PyIDispatch' else getattr(item, '_oleobj_', None)
    return raw if type(raw).__name__ == 'PyIDispatch' else None


def _same_numbers(raw, wrapped, members):
    """Whether an object answers to the members under the numbers its typed interface has for them."""
    try:
        return all(raw.GetIDsOfNames(name) == wrapped.GetIDsOfNames(name) for name in members)
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return False


def _as(kind, pointer):
    wrapped = kind.__new__(kind)
    wrapped.__dict__['_oleobj_'] = pointer
    return wrapped


def typed_list(objects, interface, members, wrap=None):
    """[typed(item, interface)] of the objects of one array. members: every member the caller is going to use. wrap: the
    caller's own typed()."""
    wrap = wrap or typed
    objects = list(objects or [])
    raw = [_dispatch(item) for item in objects]
    if not objects or None in raw:
        return [wrap(item, interface) for item in objects]
    key = (interface, tuple(members))
    kind = _kinds.get(key)
    if kind is None:
        first = wrap(objects[0], interface)
        pointer = _dispatch(first)
        if pointer is None or not _same_numbers(raw[0], pointer, members):
            return [first] + [wrap(item, interface) for item in objects[1:]]
        kind = _kinds[key] = type(first)
    return [_as(kind, item) for item in raw]


def raw_array(owner, member):
    """What a member without arguments answers, its objects as they came (raw pointers, a tuple of them for an array).
    owner may be a raw pointer itself."""
    pointer = _dispatch(owner)
    if pointer is None:
        return com_get(owner, member)
    import pythoncom
    flags = pythoncom.DISPATCH_METHOD | pythoncom.DISPATCH_PROPERTYGET
    return pointer.Invoke(pointer.GetIDsOfNames(member), 0, flags, True)


def body_faces(body, members, wrap=None):
    """The faces of a body (IBody2.GetFaces) as IFace2, in their order. members: what the caller uses of them."""
    return typed_list(raw_array(body, 'GetFaces'), 'IFace2', members, wrap)


def _raw_bodies(doc, kind, visible_only=False):
    """The bodies of a kind as they came, () without any; None when the document does not answer that way (a test
    double, a document that is no part)."""
    pointer = _dispatch(doc)
    if pointer is None:
        return None
    import pythoncom
    try:
        return pointer.Invoke(pointer.GetIDsOfNames('GetBodies2'), 0, pythoncom.DISPATCH_METHOD, True, kind,
                              visible_only) or ()
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return None


def solid_bodies(doc, kind=SOLID, visible_only=False):
    """The solid (or sheet) bodies of a part, hidden ones too, as IBody2; None when the document does not answer that
    way: the caller asks as before (every_solid_body does)."""
    raw = _raw_bodies(doc, kind, visible_only)
    if raw is None:
        return None
    found = typed_list(raw, 'IBody2', BODY_MEMBERS)
    return None if None in found else found


def every_solid_body(automation, doc, visible_only=False):
    """The solid bodies of a part for a loop over all of them: typed, else as the automation answers. An untyped body
    learns its members one by one, each a question of its own: 100 ms a body outside a command (list_bodies took 47 s on
    a part of 401 bodies), 6 ms inside one."""
    found = solid_bodies(doc, visible_only=visible_only)
    if found is not None:
        return found
    return (automation._get_solid_bodies(doc, False) if visible_only else automation._get_solid_bodies(doc)) or []


def solid_body_count(doc):
    """How many solid bodies a part has, hidden ones too. The pointers are counted, not wrapped: with a wrapper for every
    body the count cost 10 s on a part of 401 bodies, before and after every script (29.12.2026). Call it inside a
    read_scope: letting go of a pointer is a cross-process call as well."""
    raw = _raw_bodies(doc, SOLID)
    return len(doc.GetBodies2(SOLID, False) or ()) if raw is None else len(raw)


def untyped(item):
    """The wrapper that takes any member name, as a call through an untyped object answers it."""
    from win32com.client import dynamic
    return dynamic.Dispatch(item._oleobj_)
