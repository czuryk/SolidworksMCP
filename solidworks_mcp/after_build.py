"""What of the predicted warnings still holds once the part is built; COM-free.

The answer of an edit whose body had passed
the kernel check still said "the native union leaves an invalid body there", and seventeen warnings about a finished
part hid the one that mattered. A prediction is settled by the check that looks at the same thing in the built part.
"""

from __future__ import annotations

# The build refuses these: it succeeded, so they did not come true.
REFUSALS = {'UNION_DISCONNECTED_PREDICTED', 'CUT_SPLITS_BODY', 'CUT_LEAVES_FEWER_BODIES', 'CUT_REMOVES_ALL',
            'INTERSECTION_EMPTY', 'EDGES_NOT_FOUND', 'FILLET_EXCEEDS_GEOMETRY', 'FILLET_ROOM_TIGHT', 'CHAMFER_EDGE_TOO_FLAT',
            'FACE_BEHIND_PROFILE', 'FACE_MISS', 'SURFACE_CURVES_CROSS', 'PLANAR_SURFACE_NOT_PLANAR',
            'DRAFT_ANGLE_CLOSES_EDGES', 'EXTRUDE_END_UNCOVERED', 'EXTRUDE_END_CHECK_AMBIGUOUS'}
# A body the kernel rejects.
KERNEL = {'COPLANAR_UNION_CONTACT', 'UNION_INPUTS_TOUCH'}
# A body whose mesh is not closed.
MESH = {'NON_MANIFOLD_EDGE_PREDICTED', 'CUTTERS_TOUCH_ALONG_EDGE', 'CUTTERS_NEARLY_TOUCH'}


def final_bodies(name, components):
    """The bodies a component ended up in: its own, or those of the component that took it."""
    seen = set()
    while name in components and name not in seen:
        seen.add(name)
        item = components[name]
        if item.get('bodies'):
            return set(item['bodies'])
        name = item.get('consumed_by')
    return set()


def settle(warnings, native, kernel=None, meshes=None, build=True):
    """(the warnings that still hold, how many were settled by code). kernel, meshes: {'checked': body names or None for
    every body, 'faulty': body names} of the check that ran, None when it did not run. build: the native build kept its
    counts and selections (it always does when it succeeds)."""
    components = (native or {}).get('components') or {}

    def sound(warning, checked):
        if checked is None:
            return False
        bodies = final_bodies(warning.get('component'), components)
        names = checked.get('checked')
        return bool(bodies) and not bodies & set(checked.get('faulty') or ()) and (names is None or bodies <= set(names))
    kept, settled = [], {}
    for warning in warnings:
        code = warning.get('code')
        if build and code in REFUSALS or code in KERNEL and sound(warning, kernel) or \
                code in MESH and sound(warning, meshes):
            settled[code] = settled.get(code, 0) + 1
        else:
            kept.append(warning)
    return kept, settled


VOLUME_SURE = .002          # an end whose volume agrees with the exact draft within this is proven
SURFACE_OFF_MM = .05        # a skin farther off its draft than this is reported


def measured(native, previous=None):
    """Warnings the build itself measured; previous: the native record before an edit (its components are not told
    again).

    EXTRUDE_END_BY_VOLUME: the rays did not meet the planned end and the volume, within 1 or 2 %, let the extrude pass.
    SURFACE_OFF_DRAFT: a skin that passes beside its draft. BOOLEAN_CRUMB_DELETED: a cut that left a body of no
    thickness, taken out by a feature (automation/boolean_crumbs)."""
    before = (previous or {}).get('components') or {}
    found = []
    for name, item in ((native or {}).get('components') or {}).items():
        last = ((item.get('extrude') or {}).get('attempts') or [{}])[-1]
        if last.get('end_check') == 'draft_volume' and item.get('extrude') != (before.get(name) or {}).get('extrude'):
            planned, made = float(last['draft_volume_delta_mm3']), float(last['volume_delta_mm3'])
            share = abs(made - planned) / max(abs(planned), 1e-9)
            if share > VOLUME_SURE:
                found.append({'code': 'EXTRUDE_END_BY_VOLUME', 'component': name, 'volume_mm3': round(made, 3),
                              'draft_volume_mm3': round(planned, 3), 'difference_percent': round(100 * share, 2),
                              'rays_end_mm': last.get('end_mm'), 'expected_end_mm': last.get('expected_end_mm'),
                              'action': f'the end of {name} was confirmed by its volume only ({100 * share:.2g} % from '
                                        'the draft): no ray met the planned end. Check its depth with a section '
                                        '(inspect_model sections) where it matters'})
        off = item.get('draft_deviation') or {}
        if (off.get('max_mm') or 0.) > SURFACE_OFF_MM and off != (before.get(name) or {}).get('draft_deviation'):
            found.append({'code': 'SURFACE_OFF_DRAFT', 'component': name, 'deviation_mm': off['max_mm'],
                          'at_mm': off.get('at_mm'),
                          'action': f"SolidWorks passes {name} up to {off['max_mm']:g} mm off the draft there: sections, "
                                    'clearances and silhouettes of the draft are wrong by that much. Add a curve at '
                                    'that place, or measure the built part (inspect_model, probe_model)'})
        boolean = item.get('boolean_diagnostics') or {}
        if boolean.get('crumbs') and boolean != (before.get(name) or {}).get('boolean_diagnostics'):
            place = ', '.join(f'{value:g}' for value in boolean['crumbs'][0]['at_mm'])
            found.append({'code': 'BOOLEAN_CRUMB_DELETED', 'component': name, 'crumbs': boolean['crumbs'],
                          'feature': name + '_Crumbs',
                          'action': f'a body of {name} runs almost along a face near ({place}); SolidWorks left a body of '
                                    f"{boolean['crumbs'][0]['volume_mm3']:g} mm3 there, which the feature {name}_Crumbs "
                                    'deletes. Nothing to do; moving that face by 0.01 mm or more spares the feature'})
    return found


TUBES = {'tube', 'pipe', 'variable_tube', 'helix'}
TUBE_EXTENT_MM = .05        # GetExtremePoint is 0.025-0.035 mm off on every bent tube: no matter for a printed part.


def tubular(program):
    """Components that are tubes or made of them."""
    found = set()
    for node in (program or {}).get('nodes') or []:
        if node['kind'] in TUBES or set((node.get('geometry') or {}).get('seeds') or []) & found:
            found.add(node['id'])
    return found


def rounded(program):
    """{component: the largest fillet or chamfer in its bodies, mm}: the draft leaves these out, so a body may end that far
    inside its draft (a chamfer over a whole side, a rounded tip) and is built as planned."""
    sizes = {}
    for node in (program or {}).get('nodes') or []:
        geometry = node.get('geometry') or {}
        found = [sizes[name] for name in geometry.get('seeds') or [] if name in sizes]
        if node['kind'] in {'fillet', 'chamfer'}:
            try:
                found += [float(geometry[key]) for key in ('size', 'size2') if key in geometry] or [float('inf')]
            except (TypeError, ValueError):
                found.append(float('inf'))
        if found:
            sizes[node['id']] = max(found)
    return sizes


def one_per_body(warnings):
    """NATIVE_EXTENT_DISAGREES once per body, with its largest deviation; the other sides by name."""
    worst, others, result = {}, {}, []
    for warning in warnings:
        if warning.get('code') != 'NATIVE_EXTENT_DISAGREES':
            result.append(warning)
            continue
        body = warning.get('body')
        if body in worst:
            low, high = sorted((worst[body], warning), key=lambda item: abs(item['delta_mm']))
            others[body].append(low)
            if high is warning:
                result[result.index(worst[body])] = warning
                worst[body] = warning
        else:
            worst[body], others[body] = warning, []
            result.append(warning)
    for body, rest in others.items():
        if rest:
            worst[body]['other_sides'] = {f"{item['axis']} {item['side']}": item['delta_mm'] for item in rest}
    return result
