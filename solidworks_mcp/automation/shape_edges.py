"""Native fillets and chamfers of shape programs beyond one size on one body; what they
are is said in shape_edges of the package (COM-free).

Measured on SW2026 SP2.1 (28.12.2026, and 13.12.2026 for the script helpers in build_edges):
- one fillet feature on edges of two bodies changes only one of them: every body gets a feature of its own;
- a chamfer of two distances lays the first one on the second face its first edge names (IEdge.GetTwoAdjacentFaces2), and
  the edges joined to that one follow it; the flip option changes nothing. So the numbers are given in that order, and
  the distances are measured on both faces beside every edge afterwards;
- a chamfer of one size (a distance and 45 degrees) fails as a whole when the faces at one of its edges turn by 45 degrees or
  less, whatever the size; the same distance on both sides builds there (29.12.2026);
- the radii of a variable fillet go to the distinct vertices of its edges in the order of their selection and are read back
  from its definition; the radius runs smoothly between the vertices;
- a full round takes its side faces with marks 2 and 4 and the face between them with mark 512.
"""

from __future__ import annotations

import math

from ..shape_edges import longest_axis, radius_at
from ..shape_program import ProgramError
from .com_utils import com_get, create_select_data, typed
from .shape_parametric import persist, restore, short_dimension

PROPAGATE = 4                   # swFeatureChamferTangentPropagation
DISTANCES = 2                   # swChamferDistanceDistance
SAME_PLACE_MM = 1e-3
MOST_READ = 300                 # edges whose faces are read after a failure


def build_edges(c, spec):
    """One feature per body of the component, more where two distances need it; the last one is named after it."""
    from .shape_constructors import keep, seed_bodies
    name, info, seed = spec['id'], spec['edge_feature'], spec['seeds'][0]
    c.stage = 'native_' + info['kind']
    make = (whole_round if info.get('full_round') else plain if 'size2' not in info else
            two_distances if info['kind'] == 'chamfer' else changing_radius)
    bodies = seed_bodies(c, spec)
    features, results, count, without, targets = [], [], 0, [], {}
    c.edge_selection = 'feature'
    for number, body_name in enumerate(bodies, start=1):
        others = c.body_names() - {body_name}
        try:
            made, edges = make(c, body_name, info)
        except ProgramError as exc:
            # A piece the two components do not meet on keeps its edges.
            if exc.code != 'EDGES_NOT_FOUND' or len(bodies) == 1:
                raise
            without.append(number)
            results.append(body_name)
            continue
        body = body_beside(c, others)
        if len(bodies) > 1:
            # A name of its own at once: a body called after its feature follows every rename of that feature.
            body.Name = f'{name}_{number}'
        results.append(str(com_get(body, 'Name')))
        features += made
        count += edges
    c.require(bool(features), 'No edge matches the selector ' + repr(info['edges']) + ' on any body', 'EDGES_NOT_FOUND')
    for number, feature in enumerate(features[:-1], start=1):
        label = f'{name}_Piece{number}'
        feature.Name = label
        c.require(str(com_get(feature, 'Name')) == label, f'SolidWorks kept the name {com_get(feature, "Name")} instead of '
                  f'{label}: another feature of the part has it', 'NATIVE_NAME_COLLISION', names=[label])
        c.feature_refs[label] = persist(c.doc, feature)
    names = [f'{name}_Piece{number}' for number in range(1, len(features))] + [name]
    keep(c, spec, features[-1], [c.a._find_body(c.doc, body) for body in results], [seed], edge_count=count,
         edges=info['edges'], **({'pieces': len(bodies)} if len(bodies) > 1 else {}),
         **({'pieces_without_edges': without} if without else {}),
         **({'edge_selection': c.edge_selection} if c.edge_selection != 'feature' else {}))
    if 'size2' not in info and not info.get('full_round'):
        targets['size'] = ['D1@' + label for label in names]
    elif info['kind'] == 'chamfer':
        found = [side_dimensions(c, feature, info['size'], info['size2']) for feature in features]
        targets.update(size=[item[0] for item in found], size2=[item[1] for item in found])
    c.bind_dimensions(spec, targets)


def body_beside(c, others):
    """The one body that is not among the others: the piece as the last feature left it."""
    left = [body for body in c.bodies() if str(com_get(body, 'Name')) not in others]
    c.require(len(left) == 1 and int(com_get(left[0], 'GetFaceCount')) > 0, 'The edge feature did not keep one solid body')
    return left[0]


def plain(c, body_name, info):
    feature, edges = c.edge_piece(body_name, info)
    return [feature], edges


# ---------------------------------------------------------------------------------------------
# A distance on each side
# ---------------------------------------------------------------------------------------------

def flattest(edges):
    """(degrees, [x, y, z] mm) of the edge whose faces turn the least, tangent ones left out; None when none can be read."""
    from .build_edges import _edge_points, edge_convexity
    found = None
    for edge in edges[:MOST_READ]:
        facts = edge_convexity(edge)
        turn = abs(180. - facts['dihedral_deg']) if facts else 0.
        if turn > 0. and (found is None or turn < found[0]):
            found = turn, [round(v, 3) for v in _edge_points(edge, (.5,))[0]]
    return found


def sided_edges(c, body, selector):
    """The selected edges with their two faces and which of them is the first side: the flat face of a planar_loop, the
    faces of the first component of between, any of the two when the edges are 'all' (both sides take the same then).
    {edge, faces: ids (first side, second side), first: 0 | 1, middle, ends}."""
    from .build_edges import _edge_points
    edges, either = c.select_edges(body, selector), bool(selector.get('all'))
    if either:
        is_first = None
    elif 'planar_loop' in selector:
        flat = {persist(c.doc, face) for face in c.end_faces(body, selector['planar_loop'])}

        def is_first(face):
            return persist(c.doc, face) in flat
    else:
        names = selector['between']
        owned = c.owned_features(names[0])

        def is_first(face):
            if c.edge_selection == 'feature':
                return str(com_get(com_get(face, 'GetFeature'), 'Name')) in owned
            return c.face_component(face, names) == names[0]
    rows = []
    for edge in edges:
        pair = [face for face in com_get(edge, 'GetTwoAdjacentFaces2') or [] if face is not None]
        sides = [is_first(face) for face in pair] if not either else [True, False][:len(pair)]
        if len(pair) != 2 or sides[0] == sides[1]:
            continue
        first = sides.index(True)
        start, middle, end = _edge_points(edge, (0., .5, 1.))
        rows.append({'edge': edge, 'first': first, 'faces': [persist(c.doc, pair[first]), persist(c.doc, pair[1 - first])],
                     'middle': middle, 'ends': [start, end]})
    return rows


def chains(rows):
    """The edges in runs that meet at their ends."""
    groups = []
    for row in rows:
        near = [group for group in groups if any(math.dist(a, b) < SAME_PLACE_MM for other in group
                                                 for a in other['ends'] for b in row['ends'])]
        joined = [other for group in near for other in group] + [row]
        groups = [group for group in groups if group not in near] + [joined]
    return groups


def chamfered(c, rows, info, turned):
    """One chamfer feature on these edges, or None. turned: the distances the other way round than the rule says."""
    c.doc.ClearSelection2(True)
    for index, row in enumerate(rows):
        if not typed(row['edge'], 'IEntity').Select4(index > 0, create_select_data(c.doc, 1)):
            c.doc.ClearSelection2(True)
            return None
    first, second = info['size'] / 1000., info['size2'] / 1000.
    if (rows[0]['first'] == 0) != turned:
        first, second = second, first
    manager = typed(c.doc.FeatureManager, 'IFeatureManager')
    feature = manager.InsertFeatureChamfer(PROPAGATE, DISTANCES, first, 0., second, 0., 0., 0.)
    c.doc.ClearSelection2(True)
    if feature is not None and str(com_get(feature, 'GetTypeName2')) != 'Chamfer':
        c.delete_feature(feature)
        return None
    return feature


def on_the_wrong_side(c, rows, info):
    """The edges whose chamfer has its distances on the other faces: measured from the middle of the old edge to what is
    left of both faces. A face that is gone says nothing."""
    from .build_edges import _gap
    wrong = []
    for row in rows:
        planned = other = 0.
        for reference, here, there in zip(row['faces'], (info['size'], info['size2']), (info['size2'], info['size'])):
            try:
                face = restore(c.doc, reference)
            except ProgramError:
                continue
            gap = _gap(typed(face, 'IFace2'), row['middle'])
            planned, other = planned + abs(gap - here), other + abs(gap - there)
        if planned > other + 1e-6:
            wrong.append(row)
    return wrong


def two_distances(c, body_name, info):
    """Chamfers with a distance of their own on each side: one feature when every edge comes out right, else one per run of
    edges, each with its numbers turned round where they must be."""
    others = c.body_names() - {body_name}
    rows = sided_edges(c, c.a._find_body(c.doc, body_name), info['edges'])
    c.require(bool(rows), 'No edge matches the selector ' + repr(info['edges']), 'EDGES_NOT_FOUND')
    runs = [[row['middle'] for row in run] for run in chains(rows)]
    made = []
    for middles in ([[row['middle'] for row in rows]] if len(runs) > 1 else []) + runs:
        whole = len(runs) > 1 and len(middles) == len(rows)
        feature = None
        for turned in (False, True):
            now = [row for row in sided_edges(c, body_beside(c, others), info['edges'])
                   if any(math.dist(row['middle'], at) < SAME_PLACE_MM for at in middles)]
            feature = chamfered(c, now, info, turned) if now else None
            if feature is None:
                continue
            if not on_the_wrong_side(c, now, info):
                break
            c.delete_feature(feature)
            feature = None
            if whole:
                # Runs that want their numbers in different orders need features of their own.
                break
        if feature is None and whole:
            continue
        if feature is None:
            raise ProgramError('EDGE_FEATURE_FAILED', f"The native chamfer failed for {info['size']} mm on the first side and "
                               f"{info['size2']} mm on the second. Reduce them or narrow the edges", component=c.component,
                               stage=c.stage, size_mm=info['size'], size2_mm=info['size2'], edge_count=len(middles),
                               near_mm=[round(v, 3) for v in middles[0]])
        made.append(feature)
        if whole:
            break
    return made, len(rows)


def side_dimensions(c, feature, first, second):
    """The names of the two length dimensions of a chamfer, found by their values."""
    found = []
    display = com_get(feature, 'GetFirstDisplayDimension')
    while display is not None:
        dimension = com_get(display, 'GetDimension2', 0)
        found.append((short_dimension(dimension), float(com_get(dimension, 'SystemValue')) * 1000.))
        display = com_get(feature, 'GetNextDisplayDimension', display)
    names = []
    for value in (first, second):
        match = [label for label, size in found if abs(size - value) < 1e-6 and label not in names]
        c.require(bool(match), f'The chamfer has no dimension of {value} mm', 'NATIVE_DIMENSION_UNAVAILABLE',
                  dimensions=[[label, round(size, 6)] for label, size in found])
        names.append(match[0])
    return names


# ---------------------------------------------------------------------------------------------
# A radius that changes, a full round
# ---------------------------------------------------------------------------------------------

def changing_radius(c, body_name, info):
    """A variable fillet: the radius of every vertex of the edges by its place along the axis."""
    from .build_edges import _attempt_variable, _off, _read_radii, _vertex_order, _write_radii
    edges = c.select_edges(c.a._find_body(c.doc, body_name), info['edges'])
    c.require(bool(edges), 'No edge matches the selector ' + repr(info['edges']), 'EDGES_NOT_FOUND')
    try:
        order = _vertex_order(edges)
    except ValueError:
        raise ProgramError('INVALID_EDGES', 'A closed round edge has no ends for a radius that changes: give one radius',
                           component=c.component, stage=c.stage) from None
    points = [point for point, _ in order]
    index = 'XYZ'.index(info['along']) if info.get('along') else longest_axis(points)
    low, high = min(p[index] for p in points), max(p[index] for p in points)
    c.require(high - low > SAME_PLACE_MM, f"The edges do not run along {'XYZ'[index]}: the radius has nothing to grow along",
              'INVALID_EDGES')
    radii = [radius_at(p, low, high, index, (info['size'], info['size2'])) for p in points]
    feature, _ = _attempt_variable(c.doc, edges, radii)
    if feature is None:
        builds = None
        for share in (.5, .25, .125):
            trial, _ = _attempt_variable(c.doc, c.select_edges(c.a._find_body(c.doc, body_name), info['edges']),
                                         [radius * share for radius in radii])
            if trial is not None:
                c.delete_feature(trial)
                builds = share
                break
        raise ProgramError('EDGE_FEATURE_FAILED', f"The native fillet failed for radii from {info['size']} to {info['size2']} "
                           'mm; ' + (f'{builds:g} of them builds' if builds else 'an eighth of them does not build either')
                           + '. Reduce them or narrow the edges', component=c.component, stage=c.stage, size_mm=info['size'],
                           size2_mm=info['size2'], buildable_share=builds, edge_count=len(edges))
    wrong = _off(_read_radii(c.doc, feature), order, radii)
    if wrong:
        _write_radii(c.doc, feature, order, radii)
        wrong = _off(_read_radii(c.doc, feature), order, radii)
    c.require(not wrong, 'SolidWorks keeps other radii at the ends of the edges', 'FILLET_RADII_NOT_APPLIED', kept=wrong)
    return [feature], len(edges)


def long_neighbours(c, face):
    """The faces beside the two longest edges of a flat face that do not meet: the sides of the plate it ends."""
    from .build_edges import _edge_points, _length_mm, face_loops
    rows = []
    for outer, edges in face_loops(face):
        if not outer:
            continue
        for edge in edges:
            beside = [item for item in com_get(edge, 'GetTwoAdjacentFaces2') or [] if item is not None
                      and persist(c.doc, item) != persist(c.doc, face)]
            if beside:
                start, end = _edge_points(edge, (0., 1.))
                rows.append((_length_mm(edge) or 0., beside[0], (start, end)))
    best = None
    for i, first in enumerate(rows):
        for second in rows[i + 1:]:
            apart = all(math.dist(a, b) > SAME_PLACE_MM for a in first[2] for b in second[2])
            if apart and (best is None or first[0] + second[0] > best[0] + 1e-9):
                best = (first[0] + second[0], first[1], second[1])
    return None if best is None else best[1:]


def whole_round(c, body_name, info):
    """The flat end faces of a body on one side, each made one round between its long neighbours."""
    from .build_edges import FILLET_OPTIONS, FULL_ROUND, FULL_ROUND_MARKS
    loop = info['edges']['planar_loop']
    faces = [persist(c.doc, face) for face in c.end_faces(c.a._find_body(c.doc, body_name), loop)]
    made = []
    for reference in faces:
        face = restore(c.doc, reference)
        sides = long_neighbours(c, face)
        c.require(sides is not None, 'The end face has no two sides that do not meet: a full round joins the two long faces of '
                  'a plate', 'EDGES_NOT_FOUND')
        c.doc.ClearSelection2(True)
        for index, (mark, item) in enumerate(zip(FULL_ROUND_MARKS, (sides[0], face, sides[1]))):
            c.require(bool(typed(item, 'IEntity').Select4(index > 0, create_select_data(c.doc, mark))),
                      'Cannot select the faces of the full round', 'NATIVE_SELECTION_FAILED')
        feature = typed(c.doc.FeatureManager, 'IFeatureManager').FeatureFillet3(
            FILLET_OPTIONS, 0., 0., 0., FULL_ROUND, 0, 0, None, None, None, None, None, None, None)
        c.doc.ClearSelection2(True)
        if feature is not None and str(com_get(feature, 'GetTypeName2')) != 'Fillet':
            c.delete_feature(feature)
            feature = None
        if feature is None:
            raise ProgramError('EDGE_FEATURE_FAILED', f"SolidWorks makes no full round of the {loop['side']} {loop['axis']} face: "
                               'its two long neighbours must run beside each other', component=c.component, stage=c.stage)
        made.append(feature)
    return made, 2 * len(made)
