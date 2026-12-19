"""Cosmetic threads of shape programs (H-20): model.thread(..., profile='cosmetic').

A SolidWorks cosmetic thread is an annotation on a round edge: it changes no body and shows in drawings and in the
part as a thread texture. The node finds the circular edge of its host on the thread axis with the thread radius,
nearest the thread start, and inserts the feature there (IFeatureManager.InsertCosmeticThread3, no standard: the
diameter given). The host keeps its body and its name.
"""

from __future__ import annotations

import math

from .com_utils import com_get, create_select_data, typed
from .shape_freeform import live_body

AXES = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.)}
EDGE_TOLERANCE_MM = .01
STANDARD_NONE = 0          # swCosmeticThreadStandard_e: no standard, the diameter is given
END_BLIND = 0              # swCosmeticThreadEndCondition_e: blind, length from the edge


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def thread_edges(body, plan):
    """[(offset along the axis from center mm, IEdge)] of the circular edges of body that lie on the thread axis with
    the thread radius, nearest the thread start first."""
    axis, center, radius = AXES[plan['axis']], plan['center'], float(plan['radius'])
    found = []
    for edge in list(com_get(body, 'GetEdges', default=None) or []):
        edge = typed(edge, 'IEdge') or edge
        curve = com_get(edge, 'GetCurve', default=None)
        if curve is None or not bool(com_get(curve, 'IsCircle', default=False)):
            continue
        params = [float(v) for v in list(com_get(curve, 'CircleParams', default=None) or [])]
        if len(params) < 7:
            continue
        middle = [v * 1000. for v in params[:3]]
        normal = params[3:6]
        size = math.sqrt(_dot(normal, normal)) or 1.
        if abs(abs(_dot(normal, axis)) / size - 1.) > 1e-6 or abs(params[6] * 1000. - radius) > EDGE_TOLERANCE_MM:
            continue
        offset = [m - c for m, c in zip(middle, center)]
        along = _dot(offset, axis)
        across = math.sqrt(max(0., _dot(offset, offset) - along * along))
        if across > EDGE_TOLERANCE_MM:
            continue
        found.append((along, edge))
    return sorted(found, key=lambda item: abs(item[0]))


def thread_diameter(plan):
    """The diameter SolidWorks draws the thread at: the minor one of an external thread, the major one of a hole."""
    radius, depth = float(plan['radius']), float(plan['depth'])
    return 2. * (radius + depth if plan.get('internal') else radius - depth)


def build_cosmetic_thread(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_cosmetic_thread'
    body = live_body(c, plan['host'], 'The host')
    edges = thread_edges(body, plan)
    c.require(bool(edges), f"thread {name}: {plan['host']} has no round edge of radius {plan['radius']:g} mm on the "
              f"{plan['axis']} axis through {plan['center']}: give the radius and center of the end of the rod or hole",
              'THREAD_EDGE_MISSING', host=plan['host'])
    along, edge = edges[0]
    doc.ClearSelection2(True)
    c.require(bool((typed(edge, 'IEntity') or edge).Select4(False, create_select_data(doc, 0))),
              f'thread {name}: the round edge cannot be selected', 'THREAD_EDGE_MISSING')
    manager = typed(doc.FeatureManager, 'IFeatureManager')
    diameter = thread_diameter(plan)
    note = f"M{2 * float(plan['radius']):g}x{float(plan['pitch']):g}"
    feature = manager.InsertCosmeticThread3(STANDARD_NONE, '', '', diameter * .001, END_BLIND,
                                            float(plan['length']) * .001, note)
    doc.ClearSelection2(True)
    c.require(feature is not None, f'thread {name}: SolidWorks made no cosmetic thread on the edge',
              'COSMETIC_THREAD_FAILED')
    feature = typed(feature, 'IFeature') or feature
    feature.Name = name
    c.components[name] = {'feature': name, 'bodies': [], 'face_count': 0, 'output': 'thread',
                          'dependencies': list(spec.get('seeds') or []), 'host': plan['host'],
                          'diameter_mm': round(diameter, 6), 'length_mm': float(plan['length']),
                          'edge_offset_mm': round(along, 6), 'type': str(com_get(feature, 'GetTypeName2', default=''))}
