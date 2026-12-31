"""Threads with several starts, play and lead-in cones (model.thread); COM-free.

The lock nut of a model was a hole, two coils and turned cones put together by hand, because model.thread had one start
and no play. Union with the core and turned cutters build in SolidWorks; a coil intersected with an envelope did not.
"""

from __future__ import annotations

import math

OVERSHOOT = 1.5            # turns' worth of depth a cone reaches past the end of the thread, where the coil sticks out


def wide_thread(model, name, host, *, radius, pitch, length, depth, center, axis, internal, handed, profile, starts, play,
                cones):
    """model.thread with starts > 1, play or lead_in."""
    from .shape_program import ProgramError, scalar, vector

    def number(value):
        return float(scalar(value).evaluate(model.values))

    def refuse(message, code='INVALID_THREAD', **details):
        raise ProgramError(code, f"thread '{name}': {message}", component=name, **details)
    if profile == 'cosmetic':
        refuse("starts, play and lead_in shape a real thread; profile='cosmetic' has no geometry")
    if axis not in ('X', 'Y', 'Z') or handed not in ('right', 'left'):
        refuse("axis is 'X', 'Y' or 'Z'; handed is 'right' or 'left'", 'INVALID_HELIX')
    radius, pitch, length, depth = (number(v) for v in (radius, pitch, length, depth))
    if not (radius > 0 and pitch > 0 and length > 0 and depth > 0) or not 0 <= play < 5:
        refuse('radius, pitch, length and depth are positive, play is 0 to 5 mm')
    if any(cone < 0 for cone in cones) or sum(cones) > length:
        refuse(f'lead_in is 0 or more and both cones fit into the length of {length:g} mm')
    lead = starts * pitch
    turns = length / lead
    if turns > 200:
        refuse('at most 200 turns')
    base = [number(v) for v in vector(center)]
    grown = play if internal else -play
    reach = depth + grown                       # how far the profile stands out of (cuts into) the surface
    if reach <= .05:
        refuse(f'play {play:g} mm leaves nothing of a profile {depth:g} mm deep')
    if not internal and depth >= radius:
        refuse('an external depth is below the radius')
    if profile == 'round':
        if 2 * reach >= pitch:
            refuse(f'neighbouring threads touch: 2 x (depth {depth:g} {"+" if grown >= 0 else "-"} play {play:g}) is not below '
                   f'the pitch {pitch:g}', 'COIL_TURNS_TOUCH')
        section = None
    else:
        # The flanks of the plain v60 profile moved out (in) by the play; its root reaches a little under the surface.
        overlap = min(.05 * depth, .05)
        slope = math.tan(math.radians(30.))
        crest = pitch / 8. / 2. + grown / math.cos(math.radians(30.)) - grown * slope
        root = crest + (reach + overlap) * slope
        if crest <= .02:
            refuse(f'play {play:g} mm leaves no crest of a pitch {pitch:g}: at most '
                   f'{pitch / 16. / (1. / math.cos(math.radians(30.)) - slope):.3g} mm')
        if 2 * root >= pitch:
            refuse(f'a 60-degree profile {reach:g} mm deep is {2 * root:.3g} mm wide at its root, not below the pitch {pitch:g}',
                   'THREAD_FLANKS_TOUCH')
        section = [(-overlap, -root), (-overlap, root), (reach, crest), (reach, -crest)]
    coils = []
    for k in range(starts):
        label = name + '_Coil' + (str(k + 1) if starts > 1 else '')
        turn = 360. * k / starts
        if section is None:
            if reach >= radius:
                refuse(f'a round profile of radius {reach:g} mm does not fit a radius of {radius:g} mm')
            coils.append(model._helix_node(label, {'radius': radius, 'pitch': lead, 'turns': turns, 'start': turn}, base,
                                           axis, handed, scalar(reach)))
        else:
            coils.append(model._helix_node(label, {'radius': radius, 'pitch': lead, 'turns': turns, 'start': turn}, base,
                                           axis, handed, scalar(reach), section=section))
    cutters = []
    past = OVERSHOOT * reach
    top = radius + reach
    for end, cone in enumerate(cones):
        if not cone:
            continue
        # Along the axis from the end of the thread inwards; the cone runs past the end with the same slope.
        place = (lambda h: length - h) if end else (lambda h: h)
        if internal:
            wide = top + reach * past / cone
            profile_points = sorted([(place(-past), wide), (place(cone), radius)])     # heights rise along the axis
        else:
            narrow = max(radius - reach * past / cone, radius - .5 * reach)
            outer = top + max(1., reach)
            profile_points = [(place(-past), narrow), (place(0.), radius), (place(cone), top + .01), (place(cone), outer),
                              (place(-past), outer)]
        cutters.append(model.revolve(f'{name}_LeadIn{end + 1}', profile_points, axis=axis, origin=base,
                                     **({} if internal else {'closed': True})))
    if internal:
        return model.combine(name, [host, *coils, *cutters], operation='difference')
    if not cutters:
        return model.combine(name, [host, *coils])
    return model.combine(name, [model.combine(name + '_Full', [host, *coils]), *cutters], operation='difference')
