"""Native surfaces of shape programs; the plans and checks are in shape_sheets (pure).

Every call was measured on SW2026 SP2.1 (6.39, outputs/mcp638/probe_s5*.py):
- boundary surface: the curve sketches selected as features, dir1 with mark 1 and dir2 with mark 2, then
  IFeatureManager.InsertNetBlend2(2, n1, n2, ...); loft surface: profiles mark 1, guides mark 2,
  IModelDoc2.InsertLoftRefSurface2(False, False, False, 1.0, 0, 0);
- planar surface: a closed sketch or the open edges of a loop (mark 0), IModelDoc2.InsertPlanarRefSurface();
- offset: the faces of the sheet (mark 0), IModelDoc2.InsertOffsetSurface(d, reverse); reverse=False moves along
  the face normal;
- knit: the sheet bodies (mark 1), IFeatureManager.InsertSewRefSurface(False, solid, True, tol, gap); a solid forms
  only after ISurfaceKnitFeatureData.UseTryToFormSolid=True through ModifyDefinition; the sheets are absorbed;
- thicken: the sheet body (mark 1), FeatureBossThicken(t, side, 0, False, False, False, True): side 0 grows along
  the face normal, 1 against it, 2 both; the sheet is absorbed;
- surface cut: the cutting sheet (mark 0), IFeatureManager.InsertCutSurface(flip, 0, True, False, [target], 0);
  flip=False keeps the side the normal of the sheet points to; the cutting sheet stays: the last cut that uses it
  removes it (the sheet body, mark 0, InsertDeleteBody2(False): a feature DeleteBody, 0.2 s, the solids untouched);
- mirror of sheets: the sheet bodies (mark 256) and the plane (mark 2), InsertMirrorFeature2(True, False, False,
  False, 0).
The side of every one-sided operation is chosen from the normal of the sheet at the point nearest to the given
point, then checked with a ray after the build; the other side is tried once.

Also measured (probe_s5e.py, probe_s5f.py): while a surface body is visible, a STEP of the part holds every body as
one shell-based surface model (4 solids: 0 MANIFOLD_SOLID_BREP, 4 CLOSED_SHELL, 3 OPEN_SHELL); with the sheets hidden
the solids are solids again. Each HideBody raises the update stamp by one and leaves the part dirty, so the sheets
are hidden at the end of a build (hide_sheets), never during an export. A boss up_to_next passes through a visible
sheet to the next solid. Rays (RayIntersections) reach hidden sheets; a build shows the sheets it uses again before it
selects them (live_sheets). Hidden curve sketches are selected as features: an edit rebuilt a skin through two hidden
preserved curves and a new one (tests/live_shape_surfaces.py).
"""

from __future__ import annotations

import logging
import math

import pythoncom
from win32com.client import VARIANT

from ..shape_freeform import dot, norm, sub, unit
from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, create_select_data, typed
from .shape_freeform import _spline_sketch, live_body, mass, ray_hits
from .shape_parametric import persist

logger = logging.getLogger(__name__)

SIDE_TOLERANCE_MM = 0.02
EDGE_CHORD_MM = 0.005         # the edges of a surface are read at most this far off their curves
KNIT_GAP_MM = 0.1


def build_sheet(c, spec):
    {'boundary_surface': build_through_curves, 'loft_surface': build_through_curves, 'planar_surface': build_planar,
     'offset_surface': build_offset, 'knit': build_knit, 'thicken': build_thicken,
     'cut_with_surface': build_cut}[spec['kind']](c, spec)


# ---------------------------------------------------------------------------------------------
# Bodies, selection, names
# ---------------------------------------------------------------------------------------------

def sheet_bodies(doc):
    return [typed(b, 'IBody2') for b in (typed(doc, 'IPartDoc').GetBodies2(1, False) or [])]


def sheet_names(doc):
    return {str(com_get(b, 'Name')) for b in sheet_bodies(doc)}


def find_sheet(c, name):
    found = [b for b in sheet_bodies(c.doc) if str(com_get(b, 'Name')) == name]
    c.require(len(found) == 1, f'The surface body {name} is missing', 'NATIVE_BODY_MAPPING_STALE', body=name)
    return found[0]


def live_sheets(c, component, role):
    """The sheet bodies of a component, or an error naming the component that consumed them."""
    item = c.components.get(component) or {}
    names = item.get('sheets') or []
    if not names and item.get('consumed_by'):
        raise ProgramError('HOST_CONSUMED', f"{role} {component} is consumed by {item['consumed_by']}",
                           component=c.component, host=component, consumed_by=item['consumed_by'], stage=c.stage)
    c.require(bool(names), f'{role} {component} has no surface body', 'SURFACE_BODY_SCOPE', host=component)
    bodies = [find_sheet(c, name) for name in names]
    for body in bodies:
        if not bool(com_get(body, 'Visible')):
            body.HideBody(False)     # hidden at the end of an earlier build: shown while it is used
    return bodies


def hide_sheets(doc):
    """Hide the visible surface bodies of a part that has solid bodies, at the end of a build; the names hidden.

    Measured on SW2026 SP2.1: while a surface body is visible, a STEP holds every body as one shell-based surface
    model (no MANIFOLD_SOLID_BREP), and the 3MF of all bodies holds every visible one. A part of sheets alone keeps
    them in view."""
    part = typed(doc, 'IPartDoc')
    if part is None or not (part.GetBodies2(0, True) or []):
        return []
    hidden = []
    for body in part.GetBodies2(1, True) or []:
        body = typed(body, 'IBody2')
        body.HideBody(True)
        hidden.append(str(com_get(body, 'Name')))
    return hidden


def name_bodies(c, name, bodies):
    """Name the bodies a component made name, or name_1, name_2... and read the names back."""
    result = []
    for index, body in enumerate(bodies):
        wanted = name if len(bodies) == 1 else f'{name}_{index + 1}'
        body.Name = wanted
        actual = str(com_get(body, 'Name'))
        c.require(actual == wanted, f'SolidWorks kept the body name {actual} instead of {wanted}',
                  'BODY_RENAME_REFUSED', requested=wanted, actual=actual)
        result.append(actual)
    return result


def feature_count(doc):
    return int(com_get(doc, 'GetFeatureCount'))


def select_feature(c, key, append, mark):
    feature = c.a._find_feature(c.doc, key)
    c.require(feature is not None, f'{key} has no native feature', 'SURFACE_INPUT_MISSING', input=key)
    c.require(bool(feature.Select2(append, mark)), f'Cannot select {key}', 'SURFACE_SELECTION_FAILED', input=key)


def select_body(c, body, append, mark, what):
    c.require(bool(body.Select2(append, create_select_data(c.doc, mark))), f'Cannot select {what}',
              'SURFACE_SELECTION_FAILED')


def area(bodies):
    return round(sum(float(typed(f, 'IFace2').GetArea()) for b in bodies for f in (b.GetFaces() or [])) * 1e6, 4)


def consume(c, keys, name, role='sheets'):
    for key in keys:
        item = c.components[key]
        item['bodies'] = []
        item['sheets'] = []
        item['face_count'] = 0
        item['consumed_by'] = name


def record(c, name, spec, sheets=(), solids=(), **facts):
    c.components[name] = {'feature': name, 'bodies': list(solids), 'sheets': list(sheets),
                          'output': 'sheet' if sheets and not solids else 'solid',
                          'face_count': sum(int(com_get(b, 'GetFaceCount')) for b in
                                            [find_sheet(c, n) for n in sheets] +
                                            [c.a._find_body(c.doc, n) for n in solids]),
                          'dependencies': list(spec.get('seeds') or []), **facts}


def drop(c, feature, what):
    deleted = bool(c.a._delete_feature_object(c.doc, feature, str(com_get(feature, 'Name'))))
    c.require(deleted, f'A rejected {what} could not be deleted', 'SURFACE_ROLLBACK_FAILED')


# ---------------------------------------------------------------------------------------------
# Sides of a sheet
# ---------------------------------------------------------------------------------------------

def nearest_on(c, bodies, point):
    """(model point, distance) on the faces of bodies nearest to point."""
    best = None
    for body in bodies:
        for face in body.GetFaces() or []:
            q = typed(face, 'IFace2').GetClosestPointOn(*[v / 1000. for v in point])
            if q is None:
                continue
            xyz = tuple(float(v) * 1000. for v in list(q)[:3])
            distance = math.dist(point, xyz)
            if best is None or distance < best[1]:
                best = (xyz, distance)
    c.require(best is not None, 'No face of the sheet to measure against', 'SURFACE_SIDE_UNRESOLVED')
    return best


def side_of(c, bodies, point, what):
    """(+1 when point lies on the side the sheet normal points to, else -1; the foot point; the distance)."""
    foot, distance = nearest_on(c, bodies, point)
    c.require(distance > 1e-3, f'{what} lies on the sheet: it picks no side', 'SURFACE_SIDE_UNRESOLVED',
              point=[round(v, 4) for v in point])
    direction = unit(sub(foot, point))
    hits = ray_hits(c.doc, bodies, point, direction)[0]
    c.require(bool(hits), f'No ray from {what} reaches the sheet', 'SURFACE_SIDE_UNRESOLVED')
    normal = hits[0]['normal']
    sign = 1 if dot(normal, sub(point, hits[0]['point'])) > 0 else -1
    return sign, hits[0]['point'], hits[0]['distance'], direction


def inside(c, body, point):
    """Whether point lies inside a solid body: the hits of rays along three directions, odd for most of them."""
    votes = 0
    for direction in ((1., 0., 0.), (0., 1., 0.), (0.267261, 0.534522, 0.801784)):
        hits = ray_hits(c.doc, [body], point, direction)[0]
        votes += len(hits) % 2
    return votes >= 2


# ---------------------------------------------------------------------------------------------
# Builds
# ---------------------------------------------------------------------------------------------

def through_curves(c, kind, rows, crosses=()):
    """The sheet bodies of one native boundary or loft surface through curve sketches; its feature is the last one."""
    doc, before = c.doc, sheet_names(c.doc)
    doc.ClearSelection2(True)
    for index, key in enumerate(rows):
        select_feature(c, key, index > 0, 1)
    for key in crosses:
        select_feature(c, key, True, 2)
    n0 = feature_count(doc)
    if kind == 'loft_surface':
        typed(doc, 'IModelDoc2').InsertLoftRefSurface2(False, False, False, 1.0, 0, 0)
    else:
        typed(doc.FeatureManager, 'IFeatureManager').InsertNetBlend2(
            2, len(rows), len(crosses), False, 1.0, False, False, True, True, False, 0.0, 0.0, False, 0, False, False,
            0.0, False, 0.0, False, False)
    doc.ClearSelection2(True)
    made = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in before]
    c.require(feature_count(doc) > n0 and bool(made), f'SolidWorks made no {kind} through ' + ', '.join(rows) +
              (' and ' + ', '.join(crosses) if crosses else '') + ': the curves may cross each other, twist or not '
              'meet where they should', 'SURFACE_NATIVE_FAILED', curves=list(rows) + list(crosses))
    return made


def build_through_curves(c, spec):
    name, plan, kind = spec['id'], spec['freeform'], spec['kind']
    c.stage = 'native_' + kind
    if plan.get('rails'):
        return build_strips(c, spec)
    rows, crosses = (plan['profiles'], plan['guides']) if kind == 'loft_surface' else (plan['dir1'], plan['dir2'])
    made = through_curves(c, kind, rows, crosses)
    facts = {}
    if plan.get('corners'):
        from ..shape_sheets import corner_rails
        shifts = section_shifts(made, plan['corners'])
        facts = {'sections': {'match': 'guides' if crosses else 'solidworks', 'corners_checked': True}}
        rails = None if crosses or plan.get('match') else corner_rails(plan['corners'])
        if shifts and rails:
            # Guides along the corners hold the match where the sides are curved (0.01 mm off the corners).
            first = shifts
            drop(c, c.last_feature(), kind)
            guides = [str(com_get(_spline_sketch(c, f'{name}_Rail{number}', rail, False), 'Name'))
                      for number, rail in enumerate(rails, start=1)]
            made = through_curves(c, 'loft_surface', rows, guides)
            shifts = section_shifts(made, plan['corners'])
            facts['sections'].update(match='corner_guides', shifted_without_guides=first[:4])
        if shifts:
            one = shifts[0]
            raise ProgramError(
                'SECTION_MATCH_SHIFTED', f"{kind} '{name}': SolidWorks joined corner {one['corners'][0]} of section "
                f"{one['sections'][0]} with corner {one['corners'][1]} of section {one['sections'][1]}: the surface "
                'twists there, away from the draft. ' +
                ("Leave match='auto' out: sections of straight sides are then joined by strips along the corners"
                 if plan.get('match') == 'auto' else 'Draw the sections with straight sides and the same number of '
                 'corners (they are joined by strips along the corners), or split the surface at that section'),
                component=name, stage=c.stage, shifts=shifts[:8], shifted_edges=len({item['edge'] for item in shifts}))
    facts.update(skin_deviation(c, spec, made))
    c.last_feature().Name = name
    names = name_bodies(c, name, made)
    record(c, name, spec, sheets=names, area_mm2=area(made), **facts)


def skin_deviation(c, spec, made, count=32):
    """{'draft_deviation': {'max_mm', 'at_mm', 'samples'}} of a skin just built, {} when it cannot be measured.

    A boundary surface passed up to 0.6 mm off its draft and the answer said nothing,
    so sections, clearances and silhouettes taken from the draft were wrong by that much."""
    import numpy as np
    from ..shape_sheets import skin_mesh
    plan = spec['freeform']
    keys = [key for role in ('profiles', 'guides', 'dir1', 'dir2') for key in plan.get(role) or []]
    try:
        plans = {key: c.spec_index[key]['freeform'] for key in keys}
        vertices = np.asarray(skin_mesh(plan, plans, spec['kind'])[0], float)
        chosen = np.unique((np.arange(count) * .6180339887 % 1. * len(vertices)).astype(int))
        worst, at = 0., None
        for point in vertices[chosen]:
            _, distance = nearest_on(c, made, [float(v) for v in point])
            if distance > worst:
                worst, at = distance, point
    except Exception:
        logger.warning('Cannot compare %s with its draft', spec['id'], exc_info=True)
        return {}
    return {'draft_deviation': {'max_mm': round(worst, 4), 'samples': len(chosen),
                                **({} if at is None else {'at_mm': [round(float(v), 3) for v in at]})}}


def edge_points(edge, chord_mm=EDGE_CHORD_MM, closed=True):
    """One edge as a polyline in mm, at most chord_mm off the curve; [] for a closed edge with closed=False."""
    edge = typed(edge, 'IEdge')
    ends = [float(v) for v in list(edge.GetCurveParams2() or [])[:8]]
    if len(ends) < 8:
        return []
    values = []
    curve = typed(com_get(edge, 'GetCurve'), 'ICurve')
    if math.dist(ends[:3], ends[3:6]) >= 1e-9:
        values = list(curve.GetTessPts(chord_mm / 1000., 0., array_r8(ends[:3]), array_r8(ends[3:6])) or [])
    elif not closed:
        return []
    if len(values) < 6:
        values = [v for k in range(101) for v in list(curve.Evaluate(ends[6] + (ends[7] - ends[6]) * k / 100.))[:3]]
    return [tuple(1000. * float(v) for v in values[i:i + 3]) for i in range(0, len(values) - 2, 3)]


def edge_polylines(bodies, chord_mm=EDGE_CHORD_MM):
    """The open edges of bodies as polylines in mm, at most chord_mm off the curve."""
    lines = [edge_points(edge, chord_mm, closed=False) for body in bodies for edge in body.GetEdges() or []]
    return [line for line in lines if line]


def section_shifts(bodies, sections):
    from ..shape_sheets import match_shifts
    return match_shifts(edge_polylines(bodies), sections)


def build_strips(c, spec):
    """Closed sections joined corner k to corner k: a curve along every corner, a surface between neighbouring
    curves and one knit. SolidWorks has nothing left to match, and it was twice as fast as six guide curves."""
    from ..shape_sheets import STRIP_TOLERANCE_MM
    doc, name, rails = c.doc, spec['id'], spec['freeform']['rails']
    curves = [str(com_get(_spline_sketch(c, f'{name}_Rail{number}', rail, False), 'Name'))
              for number, rail in enumerate(rails, start=1)]
    sides = []
    for number, curve in enumerate(curves, start=1):
        made = through_curves(c, 'boundary_surface', [curve, curves[number % len(curves)]])
        c.require(len(made) == 1, f'Side {number} of {name} came out as {len(made)} surfaces', 'SURFACE_NATIVE_FAILED',
                  side=number)
        feature = c.last_feature()
        feature.Name = f'{name}_Side{number}'
        c.feature_refs[str(com_get(feature, 'Name'))] = persist(doc, feature)
        sides += name_bodies(c, f'{name}_Side{number}', made)
    before = sheet_names(doc) - set(sides)
    doc.ClearSelection2(True)
    for index, side in enumerate(sides):
        select_body(c, find_sheet(c, side), index > 0, 1, 'a side to knit')
    n0 = feature_count(doc)
    tolerance = STRIP_TOLERANCE_MM / 1000.
    typed(doc.FeatureManager, 'IFeatureManager').InsertSewRefSurface(False, False, True, tolerance,
                                                                     max(KNIT_GAP_MM / 1000., 2 * tolerance))
    doc.ClearSelection2(True)
    made = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in before]
    c.require(feature_count(doc) > n0 and len(made) == 1, f'The {len(sides)} sides of {name} do not knit into one '
              'surface', 'SURFACE_NATIVE_FAILED', surfaces=len(made))
    c.last_feature().Name = name
    names = name_bodies(c, name, made)
    record(c, name, spec, sheets=names, area_mm2=area(made),
           sections={'match': 'corners', 'strips': len(sides), 'open_loops': len(open_loops(made))},
           **skin_deviation(c, spec, made))


def open_loops(bodies):
    """Open edges of sheet bodies grouped into loops by shared vertices; a closed edge without vertices is a loop."""
    edges = []
    for body in bodies:
        for edge in body.GetEdges() or []:
            faces = typed(edge, 'IEdge').GetTwoAdjacentFaces2()
            if sum(f is not None for f in (faces or [])) < 2:
                edges.append(typed(edge, 'IEdge'))

    def key(vertex):
        point = typed(vertex, 'IVertex').GetPoint()
        return tuple(round(v * 1e7) for v in list(point)[:3])
    groups = []
    for edge in edges:
        start, end = edge.GetStartVertex(), edge.GetEndVertex()
        ends = set() if start is None or end is None else {key(start), key(end)}
        joined = [g for g in groups if g['points'] & ends]
        group = {'edges': [edge], 'points': set(ends)}
        for g in joined:
            group['edges'] += g['edges']
            group['points'] |= g['points']
            groups.remove(g)
        groups.append(group)
    return [g['edges'] for g in groups]


def loop_distance(edges, point):
    best = float('inf')
    for edge in edges:
        q = edge.GetClosestPointOn(*[v / 1000. for v in point])
        if q is not None:
            best = min(best, math.dist(point, [float(v) * 1000. for v in list(q)[:3]]))
    return best


def build_levels(c, spec):
    """The planar surface of an outline with islands: a sketch (<name>_Level1 ...) and a feature (<name>_Area1 ..., the last
    one <name>) per level, which SolidWorks does not make of the one sketch of the outline."""
    from .shape_freeform import outline_sketch
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    made, count = [], len(plan['levels'])
    for number, loops in enumerate(plan['levels'], start=1):
        label = f'{name}_Level{number}'
        outline_sketch(c, plan['plane'], loops, label)
        before = sheet_names(doc)
        select_feature(c, label, False, 0)
        n0 = feature_count(doc)
        typed(doc, 'IModelDoc2').InsertPlanarRefSurface()
        doc.ClearSelection2(True)
        c.require(feature_count(doc) > n0, f'SolidWorks made no planar surface of level {number} of the outline '
                  f"{plan['outline']}", 'SURFACE_NATIVE_FAILED', level=number)
        feature = c.last_feature()
        if number < count:
            feature.Name = f'{name}_Area{number}'
            c.feature_refs[f'{name}_Area{number}'] = persist(doc, feature)
        else:
            feature.Name = name
        made += [str(com_get(b, 'Name')) for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in before]
    bodies = [find_sheet(c, body) for body in made]
    names = name_bodies(c, name, bodies)
    record(c, name, spec, sheets=names, area_mm2=area([find_sheet(c, body) for body in names]), levels=count)
    consume(c, [plan['outline']], name)


def build_planar(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_planar_surface'
    if plan.get('levels'):
        return build_levels(c, spec)
    before = sheet_names(doc)
    doc.ClearSelection2(True)
    facts = {}
    if 'outline' in plan:
        select_feature(c, plan['outline'], False, 0)
    else:
        loops = open_loops(live_sheets(c, plan['sheet'], 'The sheet'))
        c.require(bool(loops), f"{plan['sheet']} has no open edge to close", 'PLANAR_SURFACE_NO_LOOP')
        loop = min(loops, key=lambda edges: loop_distance(edges, plan['at']))
        for index, edge in enumerate(loop):
            c.require(bool(typed(edge, 'IEntity').Select4(index > 0, create_select_data(doc, 0))),
                      'Cannot select the edges of the loop', 'SURFACE_SELECTION_FAILED')
        facts = {'loop_edges': len(loop), 'loop_distance_mm': round(loop_distance(loop, plan['at']), 4)}
    n0 = feature_count(doc)
    typed(doc, 'IModelDoc2').InsertPlanarRefSurface()
    doc.ClearSelection2(True)
    made = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in before]
    if feature_count(doc) <= n0 or not made:
        from .native_refusals import FLAT_MM, loop_plane
        off = {}
        if 'outline' not in plan:
            # The refused command leaves the edges it was given disconnected (RPC_E_DISCONNECTED): find them again.
            try:
                off = loop_plane(min(open_loops(live_sheets(c, plan['sheet'], 'The sheet')),
                                     key=lambda edges: loop_distance(edges, plan['at'])))
            except Exception:
                logger.warning('Cannot measure the loop of %s after the refusal', name, exc_info=True)
        c.require(off.get('deviation_mm', 0.) <= FLAT_MM, f"SolidWorks made no planar surface: the open edge loop of "
                  f"{plan.get('sheet')} nearest to at lies up to {off.get('deviation_mm')} mm off one plane",
                  'PLANAR_SURFACE_NOT_PLANAR', **facts, **off)
        c.require(False, 'SolidWorks made no planar surface: the boundary is not closed or not planar',
                  'SURFACE_NATIVE_FAILED', **facts, **off)
    c.last_feature().Name = name
    names = name_bodies(c, name, made)
    record(c, name, spec, sheets=names, area_mm2=area(made), **facts)
    if 'outline' in plan:
        consume(c, [plan['outline']], name)


def build_offset(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_offset_surface'
    sources = live_sheets(c, plan['source'], 'The source')
    distance = plan['distance']
    reverse, check = False, None
    if distance > 0:
        sign, foot, gap, direction = side_of(c, sources, plan['toward'], 'toward')
        reverse = sign < 0
        check = (plan['toward'], direction, gap - distance)
    attempts = []
    for _ in range(2):
        sources = live_sheets(c, plan['source'], 'The source')
        before = sheet_names(doc)
        doc.ClearSelection2(True)
        index = 0
        for body in sources:
            for face in body.GetFaces() or []:
                c.require(bool(typed(face, 'IEntity').Select4(index > 0, create_select_data(doc, 0))),
                          'Cannot select the faces of the source', 'SURFACE_SELECTION_FAILED')
                index += 1
        n0 = feature_count(doc)
        typed(doc, 'IModelDoc2').InsertOffsetSurface(distance / 1000., reverse)
        doc.ClearSelection2(True)
        made = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in before]
        entry = {'reverse': reverse}
        attempts.append(entry)
        if feature_count(doc) <= n0 or not made:
            entry['reason'] = 'NO_FEATURE'
            break
        if check is None:
            break
        hits = ray_hits(doc, made, check[0], check[1])[0]
        entry['distance_mm'] = None if not hits else round(hits[0]['distance'], 4)
        if hits and abs(hits[0]['distance'] - check[2]) <= SIDE_TOLERANCE_MM:
            break
        entry['reason'] = 'WRONG_SIDE'
        drop(c, c.last_feature(), 'offset')
        reverse = not reverse
        made = []
    c.require(bool(made) and 'reason' not in attempts[-1], f'offset_surface {name}: no variant built as planned',
              'SURFACE_NATIVE_FAILED', attempts=attempts)
    c.last_feature().Name = name
    names = name_bodies(c, name, made)
    record(c, name, spec, sheets=names, area_mm2=area(made), offset={'reverse': reverse, 'attempts': attempts})


def knit_open_edges(bodies):
    return sum(len(loop) for loop in open_loops(bodies))


def build_knit(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_knit'
    inputs = [body for key in plan['sheets'] for body in live_sheets(c, key, 'The sheet')]
    input_names = {str(com_get(b, 'Name')) for b in inputs}
    before_sheets, before_solids = sheet_names(doc), c.body_names()
    doc.ClearSelection2(True)
    for index, body in enumerate(inputs):
        select_body(c, body, index > 0, 1, 'a sheet to knit')
    n0 = feature_count(doc)
    tolerance = plan['tolerance_mm'] / 1000.
    typed(doc.FeatureManager, 'IFeatureManager').InsertSewRefSurface(False, plan['solid'], True, tolerance,
                                                                     max(KNIT_GAP_MM / 1000., 2 * tolerance))
    doc.ClearSelection2(True)
    c.require(feature_count(doc) > n0, 'SolidWorks made no knit of ' + ', '.join(plan['sheets']),
              'SURFACE_NATIVE_FAILED')
    feature = c.last_feature()
    feature.Name = name
    new_solids = [b for b in c.bodies() if str(com_get(b, 'Name')) not in before_solids]
    if plan['solid'] and not new_solids:
        data = typed(com_get(feature, 'GetDefinition'), 'ISurfaceKnitFeatureData')
        data.AccessSelections(doc, None)
        data.UseTryToFormSolid = True
        typed(feature, 'IFeature').ModifyDefinition(data, doc, None)
        new_solids = [b for b in c.bodies() if str(com_get(b, 'Name')) not in before_solids]
    left = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) in input_names]
    new_sheets = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in before_sheets]
    if plan['solid']:
        if len(new_solids) != 1:
            open_edges = knit_open_edges(new_sheets) if new_sheets else None
            raise ProgramError('KNIT_NOT_CLOSED', f"knit {name}: the sheets do not close up into a solid"
                               + (f' ({open_edges} open edges remain)' if open_edges else ''), component=name,
                               stage=c.stage, sheets=plan['sheets'], open_edges=open_edges,
                               solids=len(new_solids))
        names = name_bodies(c, name, new_solids)
        volume, _ = mass(new_solids)
        record(c, name, spec, solids=names, volume_mm3=round(volume, 4))
    else:
        c.require(len(new_sheets) >= 1 and not left, f'knit {name} left the sheets apart', 'SURFACE_NATIVE_FAILED')
        names = name_bodies(c, name, new_sheets)
        record(c, name, spec, sheets=names, area_mm2=area(new_sheets),
               open_edges=knit_open_edges(new_sheets))
    consume(c, plan['sheets'], name)


def build_thicken(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_thicken'
    sheets = live_sheets(c, plan['sheet'], 'The sheet')
    c.require(len(sheets) == 1, f"thicken {name}: {plan['sheet']} has {len(sheets)} surface bodies; knit them first",
              'SURFACE_BODY_SCOPE')
    thickness = plan['thickness']
    check = None
    if plan['both']:
        side = 2
    else:
        sign, foot, gap, direction = side_of(c, sheets, plan['toward'], 'toward')
        side = 0 if sign > 0 else 1
        check = (plan['toward'], direction, gap - thickness)
    attempts, made = [], []
    for _ in range(2):
        sheet = live_sheets(c, plan['sheet'], 'The sheet')[0]
        before = c.body_names()
        doc.ClearSelection2(True)
        select_body(c, sheet, False, 1, 'the sheet to thicken')
        n0 = feature_count(doc)
        typed(doc.FeatureManager, 'IFeatureManager').FeatureBossThicken(thickness / 1000., side, 0, False, False,
                                                                       False, True)
        doc.ClearSelection2(True)
        made = [b for b in c.bodies() if str(com_get(b, 'Name')) not in before]
        entry = {'side': side}
        attempts.append(entry)
        if feature_count(doc) <= n0 or len(made) != 1:
            entry['reason'] = 'NO_FEATURE' if feature_count(doc) <= n0 else 'BODY_COUNT'
            if feature_count(doc) > n0:
                drop(c, c.last_feature(), 'thicken')
            break
        if check is None:
            break
        hits = ray_hits(doc, made, check[0], check[1])[0]
        entry['near_face_mm'] = None if not hits else round(hits[0]['distance'], 4)
        if hits and abs(hits[0]['distance'] - check[2]) <= SIDE_TOLERANCE_MM:
            break
        entry['reason'] = 'WRONG_SIDE'
        drop(c, c.last_feature(), 'thicken')
        side = 1 - side
        made = []
    c.require(len(made) == 1 and 'reason' not in attempts[-1], f'thicken {name}: no variant built as planned',
              'SURFACE_NATIVE_FAILED', attempts=attempts)
    c.last_feature().Name = name
    names = name_bodies(c, name, made)
    volume, _ = mass(made)
    record(c, name, spec, solids=names, volume_mm3=round(volume, 4), thicken={'side': side, 'attempts': attempts})
    consume(c, [plan['sheet']], name)


def build_cut(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_cut_with_surface'
    sheets = live_sheets(c, plan['sheet'], 'The cutting sheet')
    c.require(len(sheets) == 1, f"cut_with_surface {name}: {plan['sheet']} has {len(sheets)} surface bodies; knit "
              'them first', 'SURFACE_BODY_SCOPE')
    sign, foot, gap, direction = side_of(c, sheets, plan['keep'], 'keep')
    flip = sign < 0
    target_names = (c.components.get(plan['target']) or {}).get('bodies') or []
    attempts, result = [], []
    for _ in range(2):
        target = live_body(c, plan['target'], 'The target')
        before_volume, _ = mass([target])
        untouched = c.body_names() - set(target_names)
        sheet = live_sheets(c, plan['sheet'], 'The cutting sheet')[0]
        doc.ClearSelection2(True)
        select_body(c, sheet, False, 0, 'the cutting sheet')
        n0 = feature_count(doc)
        typed(doc.FeatureManager, 'IFeatureManager').InsertCutSurface(
            flip, 0, True, False, VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [target]), 0)
        doc.ClearSelection2(True)
        result = [b for b in c.bodies() if str(com_get(b, 'Name')) not in untouched]
        entry = {'flip': flip}
        attempts.append(entry)
        if feature_count(doc) <= n0:
            entry['reason'] = 'NO_FEATURE'
            break
        volume, _ = mass(result)
        entry.update(bodies=len(result), volume_delta_mm3=round(volume - before_volume, 4))
        if len(result) == 1 and inside(c, result[0], plan['keep']) and volume < before_volume - 1e-6:
            break
        entry['reason'] = 'KEEP_OUTSIDE' if len(result) == 1 else 'BODY_COUNT'
        drop(c, c.last_feature(), 'surface cut')
        flip = not flip
        result = []
    c.require(len(result) == 1 and 'reason' not in attempts[-1], f'cut_with_surface {name}: no variant kept the side '
              'of keep (the sheet may not cross the target)', 'SURFACE_NATIVE_FAILED', attempts=attempts)
    c.last_feature().Name = name
    names = name_bodies(c, name, result)
    volume, _ = mass(result)
    record(c, name, spec, solids=names, volume_mm3=round(volume, 4), cut={'flip': flip, 'attempts': attempts})
    consume(c, [plan['target']], name)
    if plan.get('removes_sheet'):
        c.feature_refs[name] = persist(doc, c.a._find_feature(doc, name))        # the cut is listed before the removal
        remove_sheet(c, plan['sheet'], name + '_SheetRemoved')
        consume(c, [plan['sheet']], name)


def remove_sheet(c, component, feature_name):
    """Take the sheet of a component out of the part (Delete Body): no later component needs it."""
    doc = c.doc
    solids, bodies = c.body_names(), live_sheets(c, component, 'The cutting sheet')
    names = {str(com_get(b, 'Name')) for b in bodies}
    doc.ClearSelection2(True)
    for index, body in enumerate(bodies):
        select_body(c, body, index > 0, 0, 'the cutting sheet')
    n0 = feature_count(doc)
    typed(doc.FeatureManager, 'IFeatureManager').InsertDeleteBody2(False)
    doc.ClearSelection2(True)
    c.require(feature_count(doc) > n0 and not names & sheet_names(doc) and c.body_names() == solids,
              f'SolidWorks did not remove the cutting sheet {component} alone', 'SURFACE_NATIVE_FAILED', sheet=component)
    feature = c.last_feature()
    feature.Name = feature_name
    c.feature_refs[feature_name] = persist(doc, feature)


def mirror_sheets(c, spec):
    doc, name = c.doc, spec['id']
    c.stage = 'native_mirror_sheets'
    seeds = [body for key in spec['seeds'] for body in live_sheets(c, key, 'The mirrored sheet')]
    before = sheet_names(doc)
    plane = c.mirror_plane(name, {'plane': spec['plane'], 'frame': spec.get('mirror_frame')})
    doc.ClearSelection2(True)
    for index, body in enumerate(seeds):
        select_body(c, body, index > 0, 256, 'a sheet to mirror')
    c.require(bool(plane.Select2(True, 2)), 'Cannot select the mirror plane')
    n0 = feature_count(doc)
    typed(doc.FeatureManager, 'IFeatureManager').InsertMirrorFeature2(True, False, False, False, 0)
    doc.ClearSelection2(True)
    made = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in before]
    c.require(feature_count(doc) > n0 and len(made) == len(seeds), f'mirror {name} made {len(made)} surface bodies '
              f'of {len(seeds)}', 'SURFACE_NATIVE_FAILED')
    c.last_feature().Name = name
    names = name_bodies(c, name, made)
    record(c, name, spec, sheets=names, area_mm2=area(made))
