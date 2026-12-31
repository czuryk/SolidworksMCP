"""The meshes of a part an assembly has loaded, written again in a window of its own (acceptance of 6.46.0rc68).

SolidWorks writes the STL of selected faces from the ACTIVE document, whatever document SaveAs is called on (probe of
27.12.2026). A part of an assembly has no window, so every further tessellation of one of its bodies wrote the whole
assembly instead: two parts of a machine of 66 cost 94 and 63 s and were called open although a coarser angle closes
them. Such a part gets a window for the attempts and loses it again.

A part that follows another one, a mirrored part whose source has changed since, is rebuilt at that moment: its bodies
are new objects then, and the old ones answer neither a name nor faces.
"""

from __future__ import annotations

from contextlib import contextmanager

from .com_utils import close_name, com_get, is_rpc_disconnect, read_scope, typed


def in_front(automation, model):
    """Whether model is the active document."""
    app = getattr(automation, 'app', None)
    if app is None:
        return True
    active = com_get(typed(app, 'ISldWorks') or app, 'ActiveDoc', default=None)
    return active is not None and close_name(active) == close_name(model)


def renewed(automation, model, bodies):
    """bodies {name: IBody2} as the part holds them now: the same objects, or the new ones of the same names."""
    with read_scope(automation):
        dead = [name for name, body in bodies.items() if str(com_get(body, 'Name', default='') or '') != name]
        if not dead:
            return bodies
        present = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(model) or []}
    return {**bodies, **{name: present[name] for name in dead if name in present}}


@contextmanager
def window_of(automation, model, bodies):
    """bodies {name: IBody2} of model while it is the active document.

    A rebuild gives other objects than the ones passed in: what was read of those is the shape before it."""
    if in_front(automation, model):
        yield bodies
        return
    from .graphics_mesh import active_document
    with active_document(automation, model):
        yield renewed(automation, model, bodies)


def rebuilt(living, bodies):
    """Whether window_of gave other bodies than the ones passed in."""
    return any(living[name] is not body for name, body in bodies.items())


def another_mesh(automation, model, body, settings, deviation_mm, closed):
    """(triangles, trial, error) of the first other tessellation that closed(triangles) accepts.

    None is accepted: trial is None, triangles the first mesh written (None when there is none) and error the last
    failure. model is the active document (window_of)."""
    from .native_stl import retry_settings
    first = error = None
    for trial in retry_settings(settings, deviation_mm):
        try:
            triangles = automation._body_stl_triangles(model, body, trial)
            if closed(triangles):
                return triangles, trial, None
        except Exception as exc:
            if is_rpc_disconnect(exc) or getattr(exc, 'code', None) == 'OPERATION_CANCELLED':
                raise
            error = exc                 # a failed attempt is only a missed chance
            continue
        first = triangles if first is None else first
    return first, None, error


def told(trial):
    """What the answer says of the tessellation that closed a mesh."""
    return {'deviation_mm': round(trial['deviation_mm'], 5), 'angle_tolerance_deg': trial['angle_tolerance_deg']}
