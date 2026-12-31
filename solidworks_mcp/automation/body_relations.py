"""Read-only native body-pair evidence; unavailable results never certify a gap."""
import math

from ..shape_program import ProgramError
from .com_utils import com_get, typed, resolve_solidworks_constant

CONTACT_MM = 1e-5
NUMERIC_MM = 1e-7
# Two faces lying on each other came back as an intersection of 0.01 mm3.
# An intersection this small and this thin (2 x volume / area) is contact, not interference.
CONTACT_VOLUME_MM3 = .05
CONTACT_THICKNESS_MM = .01
# ClosestDistance agrees with the nominal geometry to about 1e-4 mm: a 0.2 mm clearance built
# exactly came back as 0.199769. A limit is met when the measured value is within this slack.
CLEARANCE_SLACK_MM = 1e-3


# Pairs of one inspect_model call (maxItems of body_pairs in shape_tools.py). The pairs are measured
# one after another; 8 made a 20-joint figure need three calls.
MAX_BODY_PAIRS = 32


def validate_pairs(queries):
    if queries is None:
        return []
    if not isinstance(queries, list) or not 1 <= len(queries) <= MAX_BODY_PAIRS:
        raise ProgramError('INVALID_BODY_PAIRS', f'Supply one to {MAX_BODY_PAIRS} targeted body pairs')
    ids = set()
    for q in queries:
        # scale: the model is printed this many times larger; clearance limits are then print mm.
        allowed = {'id', 'a', 'b', 'min_clearance_mm', 'max_clearance_mm', 'scale', 'zone', 'fit_check',
                   'local_minima'}
        if not isinstance(q, dict) or set(q)-allowed or not {'id', 'a', 'b'} <= set(q):
            raise ProgramError('INVALID_BODY_PAIRS', 'Each pair needs id, a and b')
        for key in ('fit_check', 'local_minima'):
            if key in q and not isinstance(q[key], bool):
                raise ProgramError('INVALID_BODY_PAIRS', f'{key} is true or false')
        if 'zone' in q:
            zone = q['zone']
            if (not isinstance(zone, list) or len(zone) != 2 or
                    any(not isinstance(p, list) or len(p) != 3 or
                        any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in p) for p in zone)):
                raise ProgramError('INVALID_BODY_PAIRS', 'zone is [[min x, y, z], [max x, y, z]] in mm')
        if not isinstance(q['id'], str) or not 1 <= len(q['id']) <= 80 or q['id'] in ids:
            raise ProgramError('INVALID_BODY_PAIRS', 'Pair ids must be unique nonempty strings')
        ids.add(q['id'])
        for side in ('a', 'b'):
            ref = q[side]
            if (not isinstance(ref, dict) or len(ref) != 1 or
                    not set(ref) <= {'body', 'component'} or
                    not isinstance(next(iter(ref.values())), str) or not next(iter(ref.values()))):
                raise ProgramError('INVALID_BODY_PAIRS', 'Use exactly one body or component name per endpoint')
        for key in ('min_clearance_mm', 'max_clearance_mm'):
            if key in q and (isinstance(q[key], bool) or not isinstance(q[key], (int, float)) or
                             not math.isfinite(q[key]) or q[key] < 0):
                raise ProgramError('INVALID_BODY_PAIRS', 'Clearance limits must be finite nonnegative mm')
        if q.get('min_clearance_mm', 0) > q.get('max_clearance_mm', math.inf):
            raise ProgramError('INVALID_BODY_PAIRS', 'Minimum clearance exceeds maximum')
    return queries


def _volume(body):
    props = com_get(typed(body, 'IBody2'), 'GetMassProperties', 1000.)
    if props is None or len(props) < 4:
        raise ProgramError('BODY_VOLUME_UNAVAILABLE', 'Native mass properties unavailable')
    value = float(props[3])*1e9
    if not math.isfinite(value) or value <= 0:
        raise ProgramError('BODY_VOLUME_UNAVAILABLE', 'Invalid native solid volume')
    return value


def _valid(body):
    report = com_get(typed(body, 'IBody2'), 'Check3')
    if report is None or int(com_get(typed(report, 'IFaultEntity'), 'Count')) != 0:
        raise ProgramError('BODY_KERNEL_INVALID', 'Body kernel check unavailable or failed')


def _once(body, key, read):
    """A reading of a body, taken once in a run of checks (pair_order.pair_memory): Check3 of a cabin took 3.2 s and was
    repeated for each of its 28 screws."""
    from .pair_order import current_memory
    memory = current_memory()
    return read(body) if memory is None else memory.once(body, key, read)


def body_box(body):
    """[x0, y0, z0, x1, y1, z1] mm of a body (IBody2.GetBodyBox: approximate, around the body), read once in a run."""
    def read(item):
        box = [float(v) * 1000. for v in list(com_get(item, 'GetBodyBox'))[:6]]
        if len(box) != 6 or not all(math.isfinite(v) for v in box):
            raise ProgramError('BODY_BOX_UNAVAILABLE', 'The body has no box')
        return box
    return _once(body, 'box', read)


def _apart(a, b):
    """Whether two bodies whose surfaces do not meet lie side by side: one could be inside the other only with its box
    inside the other's. SolidWorks keeps a solid body in one piece, so there is no third case. A box that cannot be
    read decides nothing."""
    from .pair_order import may_be_nested
    try:
        return not may_be_nested(body_box(a), body_box(b))
    except Exception:
        return False


def _operation(a, b, operation, shapes=None):
    """Volumes (mm3) of the bodies of a Boolean of copies. shapes (a list) receives {area_mm2, box_mm} of each:
    the size and place of an intersection."""
    # Operations2 consumes only fresh temporary copies, never document bodies.
    ca, cb = typed(a, 'IBody2').Copy2(False), typed(b, 'IBody2').Copy2(False)
    if ca is None or cb is None:
        raise ProgramError('BODY_COPY_FAILED', 'Cannot copy both bodies for a native Boolean check')
    result = typed(ca, 'IBody2').Operations2(resolve_solidworks_constant(operation), cb, 0)
    if not isinstance(result, tuple) or len(result) != 2:
        raise ProgramError('BODY_BOOLEAN_UNKNOWN', 'Unexpected native Boolean output')
    bodies, error = result
    if error != 0:
        raise ProgramError('BODY_BOOLEAN_FAILED', 'Native Boolean did not complete successfully',
                           operation=operation, native_error=error)
    values = []
    for body in bodies or []:
        _valid(body)
        values.append(_volume(body))
        if shapes is not None:
            shapes.append(_shape(body))
    return values


def _shape(body):
    """{area_mm2, box_mm [x0, y0, z0, x1, y1, z1]} of a body; None for what cannot be read."""
    item = typed(body, 'IBody2')
    try:
        props = com_get(item, 'GetMassProperties', 1000.)
        area = float(props[4]) * 1e6 if props is not None and len(props) > 4 else None
    except Exception:
        area = None
    try:
        box = com_get(item, 'GetBodyBox')
        box = [round(float(v) * 1000., 4) for v in list(box)[:6]] if box is not None else None
    except Exception:
        box = None
    return {'area_mm2': area, 'box_mm': box}


def native_intersection(a, b, boundary_distance_mm=None):
    _once(a, 'valid', _valid)
    _once(b, 'valid', _valid)
    va, vb = _once(a, 'volume', _volume), _once(b, 'volume', _volume)
    shapes = []
    volumes = _operation(a, b, 'SWBODYINTERSECT', shapes)
    volume = math.fsum(volumes)
    method = 'IBody2.Operations2_INTERSECT_on_copies'
    extra = {}
    boxes = [item['box_mm'] for item in shapes if item.get('box_mm')]
    if boxes:
        # R-05: where the intersection is (its box in the coordinates of the bodies).
        extra['box_mm'] = [min(box[i] for box in boxes) for i in range(3)] + \
                          [max(box[i] for box in boxes) for i in range(3, 6)]
    areas = [item['area_mm2'] for item in shapes if item.get('area_mm2')]
    if volumes and areas and volume <= CONTACT_VOLUME_MM3:
        thickness = 2. * volume / math.fsum(areas)
        if thickness <= CONTACT_THICKNESS_MM:
            # H-15: faces on each other; the kernel returns a sliver of their contact patch.
            return {'volume_mm3': 0., 'method': method + '_contact_sliver', 'native_error': 0, 'contact': True,
                    'sliver_volume_mm3': round(volume, 6), 'sliver_thickness_mm': round(thickness, 6), **extra}
    if not volumes and (boundary_distance_mm is None or boundary_distance_mm <= CONTACT_MM):
        # Some API versions return no intersection body for coincident geometry.
        # A zero-error cut distinguishes that case from a genuine empty overlap.
        cut = _operation(a, b, 'SWBODYCUT')
        if not cut:
            volume = va
            method += '_CUT_containment_check'
        elif not math.isclose(math.fsum(cut), va, rel_tol=1e-8, abs_tol=1e-9):
            raise ProgramError('BODY_BOOLEAN_INCONSISTENT', 'Empty intersection changed the cut volume')
        else:
            method += '_CUT_unchanged_check'
    if volume > min(va, vb)*(1+1e-6)+1e-9:
        raise ProgramError('BODY_BOOLEAN_INCONSISTENT', 'Intersection exceeds the smaller source body')
    return {'volume_mm3': volume, 'method': method, 'native_error': 0, **extra}


def _distance(doc, a, b):
    answer = typed(doc, 'IModelDoc2').ClosestDistance(a, b)
    if not isinstance(answer, tuple) or len(answer) != 3:
        raise ProgramError('BODY_DISTANCE_UNAVAILABLE', 'Unexpected ClosestDistance result')
    distance, p, q = answer
    if not math.isfinite(distance) or distance < 0:
        raise ProgramError('BODY_DISTANCE_UNAVAILABLE', 'ClosestDistance returned no solution')
    if any(v is None or len(v) != 3 or not all(math.isfinite(x) for x in v) for v in (p, q)):
        raise ProgramError('BODY_DISTANCE_UNAVAILABLE', 'Native closest points unavailable')
    if not math.isclose(math.dist(p, q), distance, rel_tol=1e-7, abs_tol=NUMERIC_MM/1000):
        raise ProgramError('BODY_DISTANCE_INCONSISTENT', 'Closest points disagree with native distance')
    return {'distance_mm': float(distance)*1000,
            'points_mm': [[float(x)*1000 for x in v] for v in (p, q)],
            'method': 'IModelDoc2.ClosestDistance_solid_bodies'}


def _failure(phase, exc):
    return {'phase': phase, 'code': getattr(exc, 'code', 'NATIVE_MEASUREMENT_FAILED'),
            'message': str(exc), 'details': getattr(exc, 'details', {}),
            'hresult': getattr(exc, 'hresult', None)}


def _pair_geometry(doc, a, b):
    """The relation of two bodies: the distance of their surfaces first, the Boolean of copies only where it decides.

    The kernel check, both volumes and the Boolean took 95 % of the time of a check, also for bodies
    100 mm apart. Surfaces that do not meet leave two cases, side by side or one inside the other, and the second needs
    a box inside a box (_apart): everywhere else the distance alone is the answer, and a Boolean that fails there
    changes nothing."""
    evidence = {'relation': 'UNKNOWN', 'boundary_distance_mm': None, 'clearance_mm': None,
                'intersection_volume_mm3': None, 'interference': None, 'errors': [],
                'volume_method': 'IBody2.GetMassProperties_numerical_integration',
                'contact_threshold_mm': CONTACT_MM,
                'coverage': 'Global body-pair minimum; not uniform local mating clearance, wall thickness or print readiness'}
    distance = None
    try:
        result = _distance(doc, a, b)
        distance = result['distance_mm']
        evidence.update(boundary_distance_mm=distance, closest_points_mm=result['points_mm'],
                        distance_method=result['method'])
    except Exception as exc:
        evidence['errors'].append(_failure('distance', exc))
    if distance is not None and distance > CONTACT_MM and _apart(a, b):
        evidence.update(relation='SEPARATED', clearance_mm=distance, intersection_volume_mm3=0., interference=False,
                        intersection_method='none needed: the surfaces are apart and no body can hold the other')
        return evidence
    try:
        intersection = native_intersection(a, b, distance)
        volume = intersection['volume_mm3']
        evidence.update(intersection_volume_mm3=volume, interference=volume > 0,
                        intersection_method=intersection['method'])
        if intersection.get('box_mm') and volume > 0:
            # Where the bodies overlap.
            evidence['intersection_box_mm'] = intersection['box_mm']
        if intersection.get('contact'):
            # H-15: faces lying on each other are contact (passes min_clearance 0), not an overlap.
            evidence.update(relation='CONTACT_OR_NEAR', clearance_mm=0., contact_sliver={
                key: intersection[key] for key in ('sliver_volume_mm3', 'sliver_thickness_mm')})
        elif volume > 0:
            evidence.update(relation='OVERLAP', clearance_mm=0.)
        elif distance is not None:
            evidence.update(relation='SEPARATED' if distance > CONTACT_MM else 'CONTACT_OR_NEAR',
                            clearance_mm=distance)
    except Exception as exc:
        evidence['errors'].append(_failure('intersection', exc))
    return evidence


def measure_pair(doc, a, b, query=None):
    """Relation, clearance and overlap of two bodies, with the clearance check of query (min_clearance_mm,
    max_clearance_mm). Inside a run of checks (pair_order.pair_memory) a pair is measured once."""
    from .pair_order import current_memory
    memory = current_memory()
    evidence = dict(_pair_geometry(doc, a, b) if memory is None else
                    memory.pair(a, b, lambda: _pair_geometry(doc, a, b)))
    distance = evidence['boundary_distance_mm']
    query = query or {}
    if 'min_clearance_mm' in query or 'max_clearance_mm' in query:
        passed = None
        strict = None
        low, high = query.get('min_clearance_mm', 0), query.get('max_clearance_mm', math.inf)
        if evidence['interference'] is True:
            passed = False
        elif evidence['relation'] != 'UNKNOWN':
            strict = low <= distance <= high
            passed = distance + CLEARANCE_SLACK_MM >= low and distance - CLEARANCE_SLACK_MM <= high
        evidence['clearance_check'] = {
            **{k: query[k] for k in ('min_clearance_mm', 'max_clearance_mm') if k in query},
            'passed': passed, 'numeric_slack_mm': CLEARANCE_SLACK_MM,
            **({'raw_mm': round(distance, 6)} if distance is not None else {}),
            **({'within_numeric_tolerance': True} if passed and strict is False else {})}
    return evidence


MAX_INTERFERENCE_PAIRS = 400


def validate_interference(options):
    """V2: {bodies: [names] (default every solid body), min_clearance_mm (0.1), max_pairs (200)} or None."""
    if options is None:
        return None
    if not isinstance(options, dict) or set(options) - {'bodies', 'min_clearance_mm', 'max_pairs', 'include_internal'}:
        raise ProgramError('INVALID_INTERFERENCE', 'interference is {bodies, min_clearance_mm, max_pairs, '
                           'include_internal}')
    if not isinstance(options.get('include_internal', False), bool):
        raise ProgramError('INVALID_INTERFERENCE', 'include_internal is true or false')
    bodies = options.get('bodies')
    if bodies is not None and (not isinstance(bodies, list) or not 2 <= len(bodies) <= 200 or
                               not all(isinstance(name, str) and name for name in bodies)):
        raise ProgramError('INVALID_INTERFERENCE', 'interference.bodies is a list of 2 to 200 body names')
    clearance = options.get('min_clearance_mm', .1)
    if isinstance(clearance, bool) or not isinstance(clearance, (int, float)) or not 0 <= clearance <= 100:
        raise ProgramError('INVALID_INTERFERENCE', 'min_clearance_mm is 0 to 100 mm')
    pairs = options.get('max_pairs', 200)
    if isinstance(pairs, bool) or not isinstance(pairs, int) or not 1 <= pairs <= MAX_INTERFERENCE_PAIRS:
        raise ProgramError('INVALID_INTERFERENCE', f'max_pairs is 1 to {MAX_INTERFERENCE_PAIRS}')
    return {'bodies': bodies, 'min_clearance_mm': float(clearance), 'max_pairs': pairs,
            **({'include_internal': True} if options.get('include_internal') else {})}


def box_distance(a, b):
    """Distance between two boxes [x0, y0, z0, x1, y1, z1] mm: a lower bound of the distance of their bodies."""
    gaps = [max(a[i] - b[i + 3], b[i] - a[i + 3], 0.) for i in range(3)]
    return math.sqrt(sum(gap * gap for gap in gaps))


def interference_scan(automation, doc, options):
    """Every pair of bodies at once. Pairs whose boxes lie farther apart than the clearance
    are skipped; the others get ClosestDistance and, where it decides, an intersection of copies (measure_pair),
    nearest boxes first, at most max_pairs. Overlaps, clearances below min_clearance_mm and unmeasured pairs come back
    by name. cancel_operation stops the scan between two pairs (reason CANCELLED, passed false)."""
    from .pair_order import pair_memory
    with pair_memory():
        return _interference_scan(automation, doc, options)


def _interference_scan(automation, doc, options):
    import time
    from .cancellation import stopper
    started = time.perf_counter()
    stop, stopped = stopper(), None
    runtime = getattr(automation, '_runtime', None)
    found = {str(com_get(b, 'Name')): b for b in automation._get_solid_bodies(doc)}
    wanted = options.get('bodies')
    if wanted is not None:
        missing = [name for name in wanted if name not in found]
        if missing:
            raise ProgramError('BODY_NOT_FOUND', ', '.join(missing[:8]), bodies=missing)
        found = {name: found[name] for name in wanted}
    boxes = {}
    for name, body in found.items():
        box = com_get(body, 'GetBodyBox', default=None)
        if box:
            boxes[name] = [float(v) * 1000. for v in list(box)[:6]]
    names = sorted(boxes)
    margin = options['min_clearance_mm'] + CLEARANCE_SLACK_MM
    candidates, pruned = [], 0
    for index, a in enumerate(names):
        for b in names[index + 1:]:
            gap = box_distance(boxes[a], boxes[b])
            if gap > margin:
                pruned += 1
            else:
                candidates.append((gap, a, b))
    candidates.sort()
    checked = candidates[:options['max_pairs']]
    overlaps, close, unknown = [], [], []
    for done, (_, a, b) in enumerate(checked):
        stopped = stop()
        if stopped:
            checked = checked[:done]
            break
        if runtime is not None:
            try:
                runtime.record_progress('interference', completed=done, total=len(checked), unit='body_pairs',
                                        pair=f'{a} - {b}')
            except Exception:
                pass            # Telemetry never stops a check.
        evidence = measure_pair(doc, found[a], found[b], {'min_clearance_mm': options['min_clearance_mm']})
        if evidence['relation'] == 'OVERLAP':
            overlaps.append({'a': a, 'b': b, 'volume_mm3': round(evidence['intersection_volume_mm3'], 4),
                             # Where the overlap is.
                             **({'box_mm': evidence['intersection_box_mm']}
                                if evidence.get('intersection_box_mm') else {})})
        elif evidence['relation'] in ('SEPARATED', 'CONTACT_OR_NEAR'):
            if evidence['clearance_mm'] + CLEARANCE_SLACK_MM < options['min_clearance_mm']:
                close.append({'a': a, 'b': b, 'clearance_mm': round(evidence['clearance_mm'], 4),
                              **({'points_mm': [[round(v, 3) for v in p] for p in evidence['closest_points_mm']]}
                                 if evidence.get('closest_points_mm') else {})})
        else:
            unknown.append({'a': a, 'b': b, 'errors': [item.get('code') for item in evidence['errors']][:3]})
    total = len(names) * (len(names) - 1) // 2
    return {'bodies': len(names), 'pairs': total, 'pruned_by_box': pruned, 'checked': len(checked),
            'not_checked': len(candidates) - len(checked), 'min_clearance_mm': options['min_clearance_mm'],
            'overlaps': overlaps, 'too_close': close, 'unknown': unknown,
            'passed': (not overlaps and not close and not unknown and len(candidates) == len(checked)),
            **({'reason': stopped or 'UNMEASURED'} if stopped or unknown else {}),
            'elapsed_ms': round((time.perf_counter() - started) * 1000)}


def local_evidence(automation, doc, query, a, b, bodies, cache_key=None):
    """fit_check, zone and local_minima of one pair: analytic fits and tessellation places."""
    from .fit_checks import analytic_faces, coaxial_fits, near_places
    result = {}
    if query.get('fit_check'):
        try:
            fits = coaxial_fits(analytic_faces(bodies[a]), analytic_faces(bodies[b]))
            low = query.get('min_clearance_mm')
            high = query.get('max_clearance_mm')
            for fit in fits:
                if low is not None or high is not None:
                    radial = fit['radial_clearance_mm']
                    fit['passed'] = ((low is None or radial + CLEARANCE_SLACK_MM >= low) and
                                     (high is None or radial - CLEARANCE_SLACK_MM <= high))
            result['fit_check'] = {'fits': fits, 'method': 'analytic cylinders (ISurface.CylinderParams), coaxial within '
                                                            '0.25 mm and 1 deg; radial = hole minus pin radius',
                                   **({} if fits else {'note': 'no coaxial pin and hole faces between these bodies'})}
        except Exception as exc:
            result['fit_check'] = {'error': _failure('fit_check', exc)}
    if query.get('zone') or query.get('local_minima'):
        try:
            from .native_mesh import document_meshes
            meshes = document_meshes(automation, doc, {a, b}, detail=True, cache_key=cache_key)
            result.update(zone_and_minima(query, meshes[a], meshes[b]))
        except Exception as exc:
            result['local_error'] = _failure('local', exc)
    return result


def zone_and_minima(query, mesh_a, mesh_b):
    """zone_check and local_minima of a pair from two tessellations {triangles, normals} (a part's bodies or, the body
    copies of two components of an assembly)."""
    from .fit_checks import near_places
    result = {}
    threshold = max(1., 3 * float(query.get('min_clearance_mm') or 0), float(query.get('max_clearance_mm') or 0) + .5)
    places, best = near_places(mesh_a['triangles'], mesh_b['triangles'], threshold_mm=threshold,
                               zone=query.get('zone'), normals_a=mesh_a.get('normals'),
                               normals_b=mesh_b.get('normals'))
    if query.get('zone'):
        zone_check = {'zone': query['zone'],
                      'method': 'tessellation of both bodies, samples every 0.12 mm; tolerance_mm bounds the '
                                'chord error of the facets there',
                      **(best or {'note': 'no faces of both bodies inside the zone'})}
        if best and ('min_clearance_mm' in query or 'max_clearance_mm' in query):
            value, error = best['min_distance_mm'], best['tolerance_mm'] + CLEARANCE_SLACK_MM
            low, high = query.get('min_clearance_mm', -math.inf), query.get('max_clearance_mm', math.inf)
            # Tri-state: a limit inside the error band of the measurement is not decided.
            if value - error >= low and value + error <= high:
                zone_check['passed'] = True
            elif value + error < low or value - error > high:
                zone_check['passed'] = False
            else:
                zone_check['passed'] = None
        result['zone_check'] = zone_check
    if query.get('local_minima'):
        result['local_minima'] = {'threshold_mm': round(threshold, 4), 'places': places,
                                  'method': 'tessellation; negative distance: inside the other body; within '
                                            'tolerance_mm (chord error of the facets) the state is contact'}
    return result


def measure_pairs(automation, doc, record, queries, cache_key=None):
    if not queries:
        return []
    bodies = {str(com_get(b, 'Name')): b for b in automation._get_solid_bodies(doc)}
    mapping = record['native']['components'] if record else {}

    def resolve(ref):
        if 'body' in ref:
            name = ref['body']
        else:
            item = mapping.get(ref['component'])
            if item is None:
                raise ProgramError('UNKNOWN_COMPONENT', ref['component'])
            if item.get('consumed_by'):
                raise ProgramError('COMPONENT_CONSUMED',
                    f"{ref['component']} is consumed by {item['consumed_by']}; address that resulting component",
                    component=ref['component'], consumed_by=item['consumed_by'])
            if len(item.get('bodies', [])) != 1:
                raise ProgramError('BODY_PAIR_SCOPE', 'Component must own one body; use explicit body names')
            name = item['bodies'][0]
        if name not in bodies:
            raise ProgramError('BODY_NOT_FOUND', name)
        return name

    resolved = [(q, resolve(q['a']), resolve(q['b'])) for q in queries]
    if any(a == b for _, a, b in resolved):
        raise ProgramError('BODY_PAIR_SCOPE', 'Choose two distinct bodies')
    from .pair_order import pair_memory
    with pair_memory():
        return _measured_pairs(automation, doc, resolved, bodies, cache_key)


def _measured_pairs(automation, doc, resolved, bodies, cache_key):
    result = []
    for q, a, b in resolved:
        item = {'id': q['id'], 'a': q['a'], 'b': q['b'], 'body_a': a, 'body_b': b,
                **measure_pair(doc, bodies[a], bodies[b], q)}
        if q.get('fit_check') or q.get('zone') or q.get('local_minima'):
            item.update(local_evidence(automation, doc, q, a, b, bodies, cache_key))
            if item.get('relation') == 'CONTACT_OR_NEAR' and (item.get('fit_check') or {}).get('fits'):
                item['coverage'] = ('Global minimum: the bodies touch somewhere; fit_check gives the clearance of '
                                    'each coaxial pin and hole')
        result.append(item)
    return result
