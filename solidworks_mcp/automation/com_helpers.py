"""Helpers for expert execute_python scripts that hide the usual SolidWorks COM traps.

Seen in a session: doc.GetTitle is a property ('str' object is not callable), GetExtremePoint
returns a tuple ('tuple' object is not callable when called twice), Face.GetClosestPointOn and
ISurface.Identity are 'Member not found' through dynamic dispatch. Every helper works in mm.
"""

from __future__ import annotations

from .com_utils import com_get, typed


def closest_point(face, xyz_mm):
    """Point of a face nearest to xyz (mm), as [x, y, z] mm; IFace2.GetClosestPointOn through the typed wrapper."""
    answer = typed(face, 'IFace2').GetClosestPointOn(*[float(v) / 1000. for v in xyz_mm])
    return [float(v) * 1000. for v in list(answer)[:3]] if answer else None


def extreme_point(body, direction):
    """Farthest point of a body along direction, as [x, y, z] mm (IBody2.GetExtremePoint returns (ok, x, y, z))."""
    answer = typed(body, 'IBody2').GetExtremePoint(*[float(v) for v in direction])
    if not answer or not answer[0]:
        return None
    return [float(v) * 1000. for v in answer[1:4]]


def face_owner(face, ownership=None):
    """Feature that made a face, and the shape component when the part's ownership map is given."""
    feature = com_get(typed(face, 'IFace2'), 'GetFeature', default=None)
    name = str(com_get(feature, 'Name')) if feature is not None else None
    if ownership and name:
        from .shape_parametric import feature_owners
        return {'feature': name, 'component': feature_owners(ownership).get(name, name)}
    return name


def body_by_name(name, doc=None, automation=None):
    """Solid body of the active part by name, or None."""
    from .. import server
    automation = automation or server.sw_automation
    doc = doc or automation.app.ActiveDoc
    for body in automation._get_solid_bodies(doc) or []:
        if str(com_get(body, 'Name')) == name:
            return body
    return None


def surface_kind(face):
    """'plane', 'cylinder', 'cone', 'sphere', 'torus', 'bspline' or 'other' of a face (ISurface.Identity, typed)."""
    surface = typed(com_get(typed(face, 'IFace2'), 'GetSurface'), 'ISurface')
    identity = int(surface.Identity())
    return {4001: 'plane', 4002: 'cylinder', 4003: 'cone', 4004: 'sphere', 4005: 'torus',
            4006: 'bspline'}.get(identity, 'other')


def doc_title(doc):
    """Title of a document; GetTitle is a property in dynamic dispatch, a method in the typed wrapper."""
    return str(com_get(doc, 'GetTitle'))


HELPERS = {'closest_point': closest_point, 'extreme_point': extreme_point, 'face_owner': face_owner,
           'body_by_name': body_by_name, 'surface_kind': surface_kind, 'doc_title': doc_title}


def call_hint(message):
    """The right call form for the COM traps an execute_python error message shows, or None."""
    text = str(message)
    if "'str' object is not callable" in text:
        return ('A COM property was called like a method (doc.GetTitle, body.Name): drop the parentheses or use '
                "com_get(obj, 'GetTitle'); doc_title(doc) does it")
    if "'tuple' object is not callable" in text:
        return ('The member returned a tuple, it is not a method to call again: GetExtremePoint(x, y, z) returns '
                '(ok, x, y, z); use extreme_point(body, (0, 1, 0)) for mm')
    if 'Member not found' in text or '0x80020003' in text.lower():
        return ("Dynamic dispatch does not expose this member: wrap the object, typed(face, 'IFace2') or "
                "typed(surface, 'ISurface'), and call it there; closest_point(face, xyz_mm) and surface_kind(face) "
                'cover GetClosestPointOn and Identity')
    if 'Type mismatch' in text:
        return ('A COM argument has the wrong type: optional objects need VARIANT(VT_DISPATCH, None) '
                "(select_by_id2 does it), arrays of doubles array_r8 from com_utils")
    return None
