"""Crumbs a cut of SolidWorks leaves beside its result, a Combine or a cut extrude (6.46.0rc68).

A cutter whose surface runs almost along a face or an edge another cutter leaves can keep a lens between the two that is
thinner than any tolerance: 0.000002 mm3, two faces, 0.0002 mm thick beside a body of 1 754 469 mm3 (a groove of
a hull part, 30.12.2026). The kernel counts it as a body, so the Boolean had two bodies where one was planned and the
build stopped; it hangs on the last digits of the inputs. A Delete Body feature, <name>_Crumbs, takes it out.

Tried on that part: with the cutters that meet at the crumb first the same Combine leaves one body, but the lens stays
on it as two slivers of 4 mm by 0.002 mm, and the mesh check of the part takes 12 s instead of 3.5 s.

An edit in place takes the crumb along with the cut. When it goes with the new values the Delete Body feature fails the
rebuild (SW2026 SP2.1), when it comes there is a body nobody owns: the part is put back and the edit runs once more with
that cut built anew (holders, shape_service._edit_shape_program).
"""

from __future__ import annotations

from .com_utils import com_get, create_select_data, typed

CRUMB_MM3 = 1e-3            # what the draft takes for fins of its meshes too (build_refusals.PIECE_MM3)
CRUMB_THICK_MM = 1e-3       # twice the volume over the area: a real piece of that volume is a cube of 0.1 mm
NEAR_MM = .05               # a body of the draft reaches a place within this
ENDING = '_Crumbs'          # of the feature that deletes the crumbs of a cut, after the name of the cut


def _size(body):
    facts = list(com_get(typed(body, 'IBody2') or body, 'GetMassProperties', 1.))
    return abs(float(facts[3])) * 1e9, abs(float(facts[4])) * 1e6


def tiny(volume, area):
    return volume < CRUMB_MM3 and 2 * volume <= CRUMB_THICK_MM * area


def crumbs(bodies, expected):
    """The bodies beyond the expected number when each of them is a crumb and none of the others is, else []."""
    if len(bodies) <= expected:
        return []
    sizes = sorted(((*_size(body), index) for index, body in enumerate(bodies)))
    small = [tiny(volume, area) for volume, area, _ in sizes]
    surplus = len(bodies) - expected
    if not all(small[:surplus]) or any(small[surplus:]):
        return []
    return [bodies[index] for _, _, index in sizes[:surplus]]


def without(bodies, expected, facts):
    """(the bodies that count, the crumbs beside them) of a cut; facts of its component receive what was found."""
    found = crumbs(bodies, expected)
    if found:
        facts['crumbs'] = report(found)
    return [body for body in bodies if not any(body is crumb for crumb in found)], found


def delete(c, name, found):
    """The Delete Body feature of these bodies."""
    from .shape_parametric import persist
    c.doc.ClearSelection2(True)
    for index, body in enumerate(found):
        c.require(bool(typed(body, 'IBody2').Select2(index > 0, create_select_data(c.doc, 0))),
                  'Cannot select a crumb of the Boolean')
    feature = typed(c.doc.FeatureManager, 'IFeatureManager').InsertDeleteBody2(False)
    c.doc.ClearSelection2(True)
    c.require(feature is not None, 'SolidWorks did not delete the crumbs of the Boolean', 'NATIVE_BOOLEAN_FAILED')
    feature.Name = name + ENDING
    c.feature_refs[name + ENDING] = persist(c.doc, feature)


def unexpected(bodies, known):
    """(text, details) of the bodies an edit left beside those the record knows."""
    extra = [body for body in bodies if str(com_get(body, 'Name')) not in known]
    if not extra:
        return '', {}
    rows = report(extra)
    small = tiny(*_size(extra[0]))
    first = rows[0]
    place = ', '.join(f'{value:g}' for value in first['at_mm'])
    text = (f': {"a crumb" if small else "a body"} of {first["volume_mm3"]:g} mm3 more near ({place})' +
            ('; a cutter runs almost along a face there. create with replace=true builds the part without it'
             if small else ''))
    return text, {'unexpected_bodies': rows, 'only_crumbs': all(tiny(*_size(body)) for body in extra)}


def refuse_unexpected(bodies, components, text='Body count changed during the edit'):
    """Stop an edit that left a body no component owns (or lost one)."""
    from ..shape_program import ProgramError
    known = {name for item in components.values() for name in item.get('bodies') or []}
    if len(bodies) != len(known):
        more, facts = unexpected(bodies, known)
        raise ProgramError('NATIVE_REBUILD_FAILED', text + more, expected_bodies=len(known), actual_bodies=len(bodies), **facts)


def holders(details, program):
    """The cuts to build anew after an edit stopped at a crumb (details of its error): those whose Delete Body feature
    lost its crumb, or those that may have left a new one: Booleans of whose bodies two or more reach the place, cut
    extrudes whose scope does, by the draft of the edited program."""
    details = details or {}
    cuts = {node['id']: node for node in program['nodes'] if node['kind'] == 'combine' or
            node['kind'] == 'extrude' and node['geometry']['operation'] == 'cut'}
    failed = [str(row.get('feature')) for row in details.get('features') or []]
    if failed and failed[0].endswith(ENDING):           # in the order of the tree: the first one is the cause
        return {name[:-len(ENDING)] for name in failed if name.endswith(ENDING)} & cuts.keys()
    rows = details.get('unexpected_bodies') or []
    if not rows or not details.get('only_crumbs'):
        return set()
    boxes = {}
    try:
        from ..shape_draft import draft_components
        for name, item in draft_components(program).items():
            solid = item.get('solid')
            if solid is not None and not solid.is_empty():
                boxes[name] = solid.bounding_box()
    except Exception:           # called while an edit fails: its own error is the answer
        return set()

    def reaches(name, place):
        box = boxes.get(name)
        return box is not None and all(box[i] - NEAR_MM <= place[i] <= box[i + 3] + NEAR_MM for i in range(3))
    least = {'combine': 2, 'extrude': 1}                # the outline of a cut extrude is no body
    return {name for name, node in cuts.items() if any(
        sum(reaches(seed, row['at_mm']) for seed in node['geometry']['seeds']) >= least[node['kind']] for row in rows)}


def report(found):
    """Volume and place of these bodies."""
    rows = []
    for body in found[:8]:
        box = list(com_get(typed(body, 'IBody2') or body, 'GetBodyBox'))
        rows.append({'volume_mm3': float(f'{_size(body)[0]:.3g}'),
                     'at_mm': [round((low + high) * 500, 3) for low, high in zip(box[:3], box[3:])]})
    return rows
