"""Live: insert_and_pocket and insert_fit of execute_python on SW2026.

    python tests/live_insert_pocket.py --output D:/.../insert_pocket_a

Two parts built in <output>, each insert cut out of its host from an outline on a plane 10 mm above the box top:
- a box (flat top at y = 20): a 16 x 20 mm outline with the floor at a depth of 14 mm, at a flat sheet, at a hidden
  plane and at a tilted plane (all the same insert: 15.94 x 19.94 x 4 mm after the 0.03 mm inset, pocket 16.14 x
  20.14 x 4 mm with the 0.10 mm clearance), an emblem joined to the insert, a name in use, a floor sheet that misses
  the outline and a min_wall_mm the insert does not meet (both rolled back: the part unchanged), insert_fit along a
  wrong direction (blocked) and on a body that overlaps the host;
- a cylinder of radius 20 along z (a curved top): a depth floor (volume by the integral of the circle), a curved floor
  sheet 3 mm under the top (a skin through arcs of radius 17: the insertion check passes on a curved contact face) and
  a round outline.
Every insert is checked: volumes worked out by hand, the wall gap 0.10 mm, the insertion path, no overlap, no kernel
faults. The report is <output>/report.json.
"""
import math

from live_common import python, run  # noqa: E402

COMMON = r"""import json, math
from tests.live_tree_part import ok


def short(answer, features=False):
    keep = ('ok', 'reason', 'step', 'volumes', 'part_changed', 'failed', 'elapsed_sec') + (('features',) if features else ())
    found = {key: answer.get(key) for key in keep if key in answer}
    if 'details' in answer:
        found['cause'] = ((answer['details'] or {}).get('diagnosis') or {}).get('cause')
    if 'checks' in answer:
        checks = answer['checks']
        walls, thick = checks.get('walls') or {}, checks.get('thickness') or {}
        found['checks'] = {'passed': checks.get('passed'), 'overlap_mm3': checks.get('overlap_mm3'),
                           'faults': checks.get('faults'), 'insertion': checks['insertion'].get('passes'),
                           'blocked_share': checks['insertion'].get('blocked_share'),
                           'gap_min_mm': walls.get('gap_min_mm'), 'host_wall_min_mm': walls.get('host_wall_min_mm'),
                           'insert_min_mm': thick.get('insert_min_mm'), 'insert_max_mm': thick.get('insert_max_mm'),
                           'host_floor_min_mm': thick.get('host_floor_min_mm')}
    return found


def state(host):
    return {'features': int(doc.GetFeatureCount), 'volume': round(volume(host), 6), 'bodies': sorted(body_names_now())}


ok(automation.create_new_part())
doc = automation.app.ActiveDoc
out = {}
"""

BOX = COMMON + r"""
outline('BOX_SK', 'top', [[(-110, 0, -20), (110, 0, -20), (110, 0, 20), (-110, 0, 20)]])
extrude_checked('boss', 'BOX_SK', end='blind', depth=20, toward=(0, 1, 0), name='BoxBoss')
rename_body('BoxBoss', 'Box')
plane('PL_TOP', axis='y', value=30)


def rect(x):
    return [(x - 8, 30, -10), (x + 8, 30, -10), (x + 8, 30, 10), (x - 8, 30, 10)]


out['depth'] = short(insert_and_pocket('Box', rect(-90), 'PL_TOP', 14, names={'insert': 'I_DEPTH', 'pocket': 'P_DEPTH'}),
                     True)
out['taken'] = short(insert_and_pocket('Box', rect(-90), 'PL_TOP', 14, names={'insert': 'I_DEPTH', 'pocket': 'P_DEPTH'}))
outline('FL_SK', 'top', [[(-80, 0, -25), (-40, 0, -25), (-40, 0, 25), (-80, 0, 25)]])
planar_surface('FLOOR', outline='FL_SK')
move_body('FLOOR', translate=(0, 16, 0))
out['sheet'] = short(insert_and_pocket('Box', rect(-60), 'PL_TOP', 'FLOOR', names={'insert': 'I_SHEET', 'pocket': 'P_SHEET'}))
plane('PL_F', axis='y', value=16)
out['plane'] = short(insert_and_pocket('Box', rect(-30), 'PL_TOP', {'plane': 'PL_F'},
                                       names={'insert': 'I_PLANE', 'pocket': 'P_PLANE'}))
# y = 16 + 0.1 (x - 0): 0.8 mm lower at one end of the outline than at the other
plane('PL_TILT', points=[(0, 16, 0), (10, 17, 0), (0, 16, 10)])
out['tilted'] = short(insert_and_pocket('Box', rect(0), 'PL_TOP', 'PL_TILT', names={'insert': 'I_TILT', 'pocket': 'P_TILT'}))
# an emblem 6 x 6 x 3 standing 2 mm proud, 1 mm in the box
outline('EMB_SK', 'top', [[(27, 0, -3), (33, 0, -3), (33, 0, 3), (27, 0, 3)]])
extrude_checked('boss', 'EMB_SK', end='blind', depth=3, toward=(0, 1, 0), name='EmbBoss')
move_body('EmbBoss', translate=(0, 19, 0))
rename_body('EmbBoss', 'Emblem')
fit = insert_fit('Emblem', 'Box', [0, -1, 0])
out['emblem_alone'] = {'passed': fit['passed'], 'failed': fit['failed'], 'overlap_mm3': fit['overlap_mm3']}
out['extra'] = short(insert_and_pocket('Box', rect(30), 'PL_TOP', 14, extra_bodies=['Emblem'],
                                       names={'insert': 'I_EXTRA', 'pocket': 'P_EXTRA'}), True)
before = state('Box')
out['uncovered'] = short(insert_and_pocket('Box', rect(60), 'PL_TOP', 'FLOOR', names={'insert': 'I_MISS', 'pocket': 'P_MISS'}))
out['uncovered_state'] = [before, state('Box')]
before = state('Box')
out['thin'] = short(insert_and_pocket('Box', rect(60), 'PL_TOP', 14, min_wall_mm=5, names={'insert': 'I_THIN', 'pocket': 'P_THIN'}))
out['thin_state'] = [before, state('Box')]
fit = insert_fit('I_DEPTH', 'Box', [1, 0, 0])
out['sideways'] = {'passed': fit['passed'], 'failed': fit['failed'], 'blocked_share': fit['insertion']['blocked_share']}
ok(automation.save_document(ARGS['path']))
print(json.dumps(out, default=str))
"""

CYLINDER = COMMON + r"""
outline('CYL_SK', 'front', [[{'circle': [(0, 0, 0), 20]}]])
extrude_checked('boss', 'CYL_SK', end='blind', depth=100, toward=(0, 0, 1), name='Cyl')
plane('PL_C', axis='y', value=30)


def rect(z):
    return [(-8, 30, z), (8, 30, z), (8, 30, z + 20), (-8, 30, z + 20)]


out['depth'] = short(insert_and_pocket('Cyl', rect(5), 'PL_C', 14, names={'insert': 'I_DEPTH', 'pocket': 'P_DEPTH'}))


def arc(z):
    return [(17 * math.sin(math.radians(a)), 17 * math.cos(math.radians(a)), z) for a in range(-40, 41, 10)]


curves({'K1': arc(27), 'K2': arc(40), 'K3': arc(53)})
out['skin'] = skin('CURVED', ['K1', 'K2', 'K3']).get('ok')
out['curved'] = short(insert_and_pocket('Cyl', rect(30), 'PL_C', 'CURVED', names={'insert': 'I_CURVED', 'pocket': 'P_CURVED'}))
out['circle'] = short(insert_and_pocket('Cyl', {'circle': [(0, 30, 70), 6]}, 'PL_C', 14,
                                        names={'insert': 'I_ROUND', 'pocket': 'P_ROUND'}))
out['bodies'] = sorted(body_names_now())
ok(automation.save_document(ARGS['path']))
print(json.dumps(out, default=str))
"""

INSET, CLEARANCE = .03, .10


def near(value, expected, tolerance=.001):
    return value is not None and abs(float(value) - expected) <= tolerance


def under_arc(radius, a):
    """The integral of sqrt(radius^2 - x^2) over [-a, a]."""
    return a * math.sqrt(radius * radius - a * a) + radius * radius * math.asin(a / radius)


def cap(half_width, length, floor=16., radius=20.):
    """Volume of the cylinder of radius above y = floor over |x| <= half_width, length long."""
    return length * (under_arc(radius, half_width) - 2 * floor * half_width)


def round_cap(r, floor=16., radius=20., steps=4000):
    """Volume of the cylinder above y = floor over a disc of radius r (Simpson)."""
    h = 2 * r / steps
    total = 0.
    for i in range(steps + 1):
        x = -r + i * h
        f = 2 * math.sqrt(max(r * r - x * x, 0.)) * (math.sqrt(radius * radius - x * x) - floor)
        total += f * (1 if i in (0, steps) else 4 if i % 2 else 2)
    return total * h / 3


def passed(answer):
    checks = (answer or {}).get('checks') or {}
    return (answer.get('ok') is True and checks.get('passed') is True and checks.get('overlap_mm3') == 0. and
            checks.get('insertion') is True and near(checks.get('gap_min_mm'), CLEARANCE, .002) and
            checks.get('faults') == {'insert': 0, 'host': 0, 'host_before': 0})


def volumes(answer):
    return (answer.get('volumes') or {}).get('insert_mm3'), (answer.get('volumes') or {}).get('host_removed_mm3')


async def main(output, report, save):
    box = await python(BOX.replace("ARGS['path']", repr(str(output / 'box.SLDPRT'))))
    cylinder = await python(CYLINDER.replace("ARGS['path']", repr(str(output / 'cylinder.SLDPRT'))))
    report.update(box=box, cylinder=cylinder)
    w, l = 16 - 2 * INSET, 20 - 2 * INSET
    insert_box, pocket_box = w * l * 4, (w + 2 * CLEARANCE) * (l + 2 * CLEARANCE) * 4
    same = all(passed(box[key]) and near(volumes(box[key])[0], insert_box) and
               near(volumes(box[key])[1], pocket_box) for key in ('depth', 'sheet', 'plane', 'tilted'))
    thickness = {key: box[key]['checks'] for key in ('depth', 'tilted')}
    half = w / 2 - .02
    insert_cyl, pocket_cyl = cap(w / 2, l), cap(w / 2 + CLEARANCE, l + 2 * CLEARANCE)
    curved_cyl = l * (under_arc(20., w / 2) - under_arc(17., w / 2))
    r1 = 6 - INSET
    checks = {
        'box: depth, flat sheet, hidden plane and tilted plane floors give the hand-worked insert and pocket, the '
        'wall gap 0.10, a free path, no overlap, no kernel faults': same,
        'box: a flat floor gives an insert 4 mm thick and 16 mm of host under it':
            near(thickness['depth']['insert_min_mm'], 4.) and near(thickness['depth']['insert_max_mm'], 4.) and
            near(thickness['depth']['host_floor_min_mm'], 16.),
        'box: the tilted floor (0.1 mm per mm) is thinnest and thickest at the ends of the outline':
            thickness['tilted']['insert_min_mm'] < 3.3 and thickness['tilted']['insert_max_mm'] > 4.7 and
            near(thickness['tilted']['insert_min_mm'] + thickness['tilted']['insert_max_mm'], 8., .01),
        'box: the feature names follow the insert and the pocket':
            box['depth']['features'] == ['I_DEPTH_Outline', 'P_DEPTH_Outline', 'I_DEPTH_Tool', 'P_DEPTH_Tool',
                                         'I_DEPTH_Copy', 'I_DEPTH_Common', 'P_DEPTH'],
        'box: a name in use is refused before anything is built':
            box['taken']['reason'] == 'NAME_TAKEN' and box['taken']['part_changed'] is False,
        'box: the emblem alone overlaps the host by 36 mm3': 'overlap' in box['emblem_alone']['failed'] and
            near(box['emblem_alone']['overlap_mm3'], 36.),
        'box: the emblem joins the insert (108 mm3, 36 of them in the band)':
            passed(box['extra']) and near(volumes(box['extra'])[0], insert_box + 72.) and
            'I_EXTRA_Join' in box['extra']['features'],
        'box: a floor sheet that misses the outline is refused with its cause and leaves the part as it was':
            box['uncovered']['reason'] == 'TOOL_FAILED' and box['uncovered']['part_changed'] is False and
            box['uncovered'].get('cause') == 'PROFILE_PAST_TARGET' and
            box['uncovered_state'][0] == box['uncovered_state'][1],
        'box: an insert thinner than min_wall_mm is refused and rolled back, the host name given back':
            box['thin']['reason'] == 'CHECK_FAILED' and box['thin']['failed'] == ['thickness'] and
            box['thin']['part_changed'] is False and box['thin_state'][0] == box['thin_state'][1],
        'box: insert_fit along a wrong direction finds the path blocked':
            box['sideways']['failed'] == ['insertion'] and box['sideways']['blocked_share'] > .1,
        'cylinder: the depth floor gives the integral of the circle': passed(cylinder['depth']) and
            near(volumes(cylinder['depth'])[0], insert_cyl, .01) and
            near(volumes(cylinder['depth'])[1], pocket_cyl, .01),
        'cylinder: the insert is thinnest at its edge (sqrt(20^2 - 7.97^2) - 16) and 4 mm at the top':
            math.sqrt(400 - (w / 2) ** 2) - 16 - 1e-4 <= cylinder['depth']['checks']['insert_min_mm']
            <= math.sqrt(400 - half ** 2) - 16 + .03 and
            near(cylinder['depth']['checks']['insert_max_mm'], 4., .002),
        'cylinder: the host wall next to the pocket is measured below the sloping rim, not as its wedge':
            cylinder['depth']['checks']['host_wall_min_mm'] > 1.,
        'cylinder: a curved floor sheet (radius 17) gives a 3 mm insert whose curved contact face passes':
            cylinder['skin'] is True and passed(cylinder['curved']) and
            near(cylinder['curved']['checks']['insert_min_mm'], 3., .01) and
            abs(volumes(cylinder['curved'])[0] - curved_cyl) < .005 * curved_cyl,
        # The pocket is the volume the host lost: the mass properties of a 125 000 mm3 body with curved trimmed faces
        # carry about 3e-6 of it (0.44 mm3 on SW2026), so that one is compared within 0.6 mm3.
        'cylinder: a round outline (radius 6) keeps the 0.10 mm gap on its curved wall': passed(cylinder['circle']) and
            near(volumes(cylinder['circle'])[0], round_cap(r1), .05) and
            near(volumes(cylinder['circle'])[1], round_cap(r1 + CLEARANCE), .6),
    }
    report['expected'] = {'insert_box': insert_box, 'pocket_box': pocket_box, 'insert_cylinder': insert_cyl,
                          'pocket_cylinder': pocket_cyl, 'curved_cylinder': curved_cyl,
                          'round_insert': round_cap(r1), 'round_pocket': round_cap(r1 + CLEARANCE)}
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, value in checks.items() if not value)
    save()


if __name__ == '__main__':
    run(main, __doc__)
