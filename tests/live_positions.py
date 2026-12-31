"""Live test of positions, ways in and tools (27.12.2026): what create measures on the bodies against what analyze
predicts on the drafts.

mechanism: a four-bar linkage driven by its angle mate: solved positions, a contact on the way, the load of the drive.
gears: a gear pair with axes the same way and against each other, turned by the mate of one side.
poses: a tower folded on two joints, a screw joint, and the same tower standing away from its start pose.
box: a lid pushed into its box and a screwdriver over its screw, free and blocked.

    python tests/live_positions.py --output outputs/<new folder> [--only mechanism,gears,...]
"""
import math
import sys

from live_common import call, expert, run
from live_document_state import script
from live_tree_edits import opened

BAR = """model.prism('{name}', [(-5, -5), ({length} + 5, -5), ({length} + 5, 5), (-5, 5)], 4, center=(0, 0, 2))
model.port('p0', (0, 0, 0), (0, 0, 1))
model.port('p1', ({length}, 0, 0), (0, 0, 1))
"""
BLOCK = """model.prism('{name}', [({x0}, {y0}), ({x1}, {y0}), ({x1}, {y1}), ({x0}, {y1})], {depth}, center=(0, 0, {z}))
"""


def bar(length, name='Bar'):
    return BAR.format(length=length, name=name)


def block(x0, y0, z0, x1, y1, z1, *ports, name='Block'):
    text = BLOCK.format(name=name, x0=x0, y0=y0, x1=x1, y1=y1, depth=z1 - z0, z=(z0 + z1) / 2.)
    return text + ''.join(f"model.port({label!r}, {tuple(at)!r}, {tuple(axis)!r})\n" for label, at, axis in ports)


def part(name, code, file, **options):
    more = ''.join(f', {key}={value!r}' for key, value in options.items())
    return f'{name} = asm.part_from_program({name!r}, code={code!r}, output_path={file!r}{more})\n'


async def make(output, name, code, mode='create'):
    """(answer of analyze, answer of create)."""
    path = output / f'{name}.SLDASM'
    drafted, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': code, 'output_path': str(path)}, True)
    assert drafted.get('success'), text[:3000]
    built, seconds, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'output_path': str(path)}, True)
    assert built.get('success'), text[:4000]
    return drafted['data'], built['data'], path


def checks(data):
    return data.get('checks') or (data.get('draft') or {}).get('checks') or []


DIRTY = """import json
from solidworks_mcp.automation.com_utils import typed
print(json.dumps(bool(typed(sw.GetOpenDocumentByName(ARGS['path']), 'IModelDoc2').GetSaveFlag())))
"""


def four_bar(extra):
    a = (40 * math.cos(math.radians(60)), 40 * math.sin(math.radians(60)))
    d = math.dist(a, (100, 0))
    along = (90**2 - 60**2 + d * d) / (2 * d)
    off = math.sqrt(90**2 - along * along)
    ux, uy = (100 - a[0]) / d, -a[1] / d
    b = (a[0] + along * ux - off * uy, a[1] + along * uy + off * ux)
    turned = lambda p, q: math.degrees(math.atan2(q[1] - p[1], q[0] - p[0]))
    return ("asm = assembly('Linkage')\n" + part('ground', bar(100), 'LB_Ground.SLDPRT', fixed=True) +
            part('crank', bar(40), 'LB_Crank.SLDPRT', at=(0, 0, 5), rotate=('z', 60)) +
            part('coupler', bar(90), 'LB_Coupler.SLDPRT', at=(*a, 10), rotate=('z', turned(a, b))) +
            part('rocker', bar(60), 'LB_Rocker.SLDPRT', at=(100, 0, 5), rotate=('z', turned((100, 0), b))) +
            part('peg', block(-2, -2, 0, 2, 2, 9), 'LB_Peg.SLDPRT', at=(-17.2, 24.6, 0), fixed=True) + """
for moving, away in ((crank, 5), (rocker, 5), (coupler, 10)):
    asm.mate.distance(ground.plane('Front'), moving.plane('Front'), away)
asm.mate.concentric(crank.port('p0'), ground.port('p0'))
asm.mate.concentric(rocker.port('p0'), ground.port('p1'))
asm.mate.concentric(coupler.port('p0'), crank.port('p1'))
asm.mate.concentric(coupler.port('p1'), rocker.port('p1'))
asm.mate.hinge_angle(ground.plane('Top'), crank.plane('Top'), 60, 10, 170, about=ground.port('p0'), name='swing')
""" + extra)


async def mechanism(output, report, save):
    case = report['mechanism'] = {}
    code = four_bar("""asm.joint('turn', crank, axis=crank.port('p0'))
asm.check.motion('turn', angles=[0, 40, 52], exclude=['coupler', 'rocker', 'ground'])
asm.check.motion(mate='swing', values=[20, 30, 40, 50, 60, 70, 80, 90, 95, 100], ignore=[(ground, peg)])
asm.check.motion(mate='swing', values=[170], gravity=(0, -1, 0))
""")
    drafted, built, path = await make(output, 'Linkage', code)
    turned, free, hit = checks(built)
    case['drafted'], case['built'], case['seconds'] = checks(drafted), checks(built), built.get('timing_ms')
    save()
    case['dirty'] = await script(DIRTY, path, path=str(path))
    contact = 60. + turned['first_contact']['position']
    met = (hit.get('first_contact') or {})
    case['contact'] = {'by_joint': contact, 'by_mate': met.get('value')}
    save()
    return (free['passed'] and free['drive']['solved'] >= 40 and sorted(free['moving']) == ['coupler', 'crank', 'rocker'] and
            not hit['passed'] and abs(met.get('value', 0) - contact) < .3 and hit['drive']['torque_nmm'] and
            not case['dirty'] and 'branch_jump' not in hit)


async def gears(output, report, save):
    case = report['gears'] = {}
    ok = True
    for way in (1, -1):
        code = ("asm = assembly('Gears')\n" + part('base', block(-20, -20, -4, 80, 20, 0, ('p0', (0, 0, 0), (0, 0, 1)), (
            'p1', (60, 0, 0), (0, 0, 1))), 'GP_Base.SLDPRT', fixed=True) +
            part('small', block(-20, -3, .5, 20, 3, 4, ('hub', (0, 0, 0), (0, 0, 1))), 'GP_Small.SLDPRT', rotate=('z', 30)) +
            part('large', block(-15, -3, .5, 15, 3, 4, ('hub', (0, 0, 0), (0, 0, way))), f'GP_Large{way}.SLDPRT',
                 at=(60, 0, 0)) + f"""
for gear, port in ((small, 'p0'), (large, 'p1')):
    asm.mate.concentric(gear.port('hub'), base.port(port), align='{'aligned' if way > 0 else 'closest'}' if gear is small else {'aligned' if way > 0 else 'anti_aligned'!r})
    asm.mate.coincident(gear.plane('Front'), base.plane('Front'), align='aligned')
asm.mate.gear(small.port('hub'), large.port('hub'), ratio=(20, 40), reverse={way < 0}, name='pair')
asm.mate.hinge_angle(base.plane('Top'), small.plane('Top'), 30, 5, 170, about=base.port('p0'), name='drive')
asm.check.motion(mate='drive', values=[70, 5])
""")
        code = code.replace("align='closest'", "align='aligned'")
        _, built, path = await make(output, f'Gears{way}', code)
        case[str(way)] = checks(built)[0]
        save()
        row = checks(built)[0]['gears'][0]
        ok = ok and row['holds'] and abs(row['measured'] - (-.5 if way > 0 else .5)) < 1e-3
    return ok


def tower(extra):
    along = (0, 1, 0)
    return ("asm = assembly('Tower')\n" + part('base', block(-120, -30, -6, 120, 30, 0), 'TW_Base.SLDPRT') +
            part('arm', block(-4, -10, 8, 4, 10, 80, ('pivot', (0, 0, 0), along)), 'TW_Arm.SLDPRT', at=(0, 0, 10),
                 fixed=False) +
            part('top', block(-15, -10, 5, 15, 10, 45, ('pivot', (0, 0, 0), along)), 'TW_Top.SLDPRT', at=(0, 0, 90),
                 fixed=False) +
            part('knob', block(-6, -6, 1, 6, 6, 10, ('thread', (0, 0, 0), (0, 0, 1))), 'TW_Knob.SLDPRT', at=(-80, 0, 0)) +
            part('bridge', block(-15, -3, 11.5, 15, 3, 15), 'TW_Bridge.SLDPRT', at=(-80, 0, 0)) + """
asm.joint('swing', [arm, top], axis=arm.port('pivot'))
asm.joint('tilt', top, axis=top.port('pivot'))
asm.joint('lock', knob, axis=knob.port('thread'), kind='screw', lead=8)
asm.pose('folded', {'swing': 80, 'tilt': -80})
""" + extra)


MOVE = """import json, math
from solidworks_mcp.automation.com_utils import array_r8, com_get, typed
from solidworks_mcp.automation.assembly_transforms import matrix16
utility = typed(com_get(sw, 'GetMathUtility'), 'IMathUtility')
turned = [('y', 30)]
tip = (80 * math.sin(math.radians(30)), 0, 10 + 80 * math.cos(math.radians(30)))
for name, place in (('TW_Arm-1', matrix16((0, 0, 10), turned)), ('TW_Top-1', matrix16(tip, turned))):
    typed(component(name), 'IComponent2').Transform2 = utility.CreateTransform(array_r8(place))
doc = typed(sw.ActiveDoc, 'IModelDoc2')
doc.EditRebuild3()
print(json.dumps(int(doc.Save3(1, 0, 0)[0] if isinstance(doc.Save3(1, 0, 0), tuple) else 1)))
"""


async def poses(output, report, save):
    case = report['poses'] = {}
    code = tower("""asm.check.path([{}, 'folded'], name='fold')
asm.check.path(['folded', {'swing': 80, 'tilt': 40}], name='too far')
asm.check.path([{}, {'lock': 90}], name='unlock')
asm.check.free_map({'swing': (0, 80), 'tilt': (-80, 80)}, step=20, goal='folded', name='chart')
""")
    drafted, built, path = await make(output, 'Tower', code)
    case['drafted'], case['built'] = checks(drafted), checks(built)
    save()
    ok = True
    for guess, found in zip(checks(drafted), checks(built)):
        ok = ok and guess['passed'] == found['passed']
        if found.get('first_contact'):
            ok = ok and abs(guess['first_contact']['position'] - found['first_contact']['position']) < .02
    fold, far, unlock, chart = checks(built)
    # The map of the drafts and the one of the built parts, and its way as a path.
    ok = ok and chart['map'] == checks(drafted)[3]['map'] and chart['passed'] and chart['way'] and '#' in ''.join(chart['map'])
    ok = ok and fold['passed'] and not far['passed'] and not unlock['passed']
    ok = ok and abs(unlock['first_contact']['pose']['lock'] - 67.5) < .3
    # The same mechanism standing at 30 degrees: the poses still count from the start pose of the program.
    await opened(path)
    case['moved'] = await script(MOVE, path)
    looked, _, text = await call('inspect_model', {'document_path': str(path), 'expected_revision': 'current'}, True)
    revision = (looked.get('data') or {}).get('revision')
    again, _, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(path), 'expected_revision': revision,
        'patch': [{'old': "name='fold')", 'new': "name='fold', step=2.5)"}, {'old': "name='too far')", 'new':
                  "name='too far', step=2.5)"}]}, True)
    case['away'] = checks(again.get('data') or {}) or text[:3000]
    save()
    if not again.get('success'):
        return False
    first, second, _, chart_away = checks(again['data'])
    ok = ok and chart_away['map'] == chart['map']
    return (ok and first['passed'] and abs(first.get('joints_stand_at', {}).get('swing', 0) - 30) < .01 and
            abs(second['first_contact']['pose']['tilt'] - far['first_contact']['pose']['tilt']) < .3)


def box(rib, bridge):
    walls = """model.prism('Outer', [(-40, -30), (40, -30), (40, 30), (-40, 30)], 40, center=(0, 0, 20))
model.prism('Inner', [(-36, -26), (36, -26), (36, 26), (-36, 26)], 40, center=(0, 0, 24))
model.tube('Post', [(30, 0, 0), (30, 0, 30)], 5)
model.tube('Bore', [(30, 0, 12), (30, 0, 31)], 1.4)
model.combine('Shell', ['Outer', 'Inner'], operation='difference')
model.combine('Boxed', ['Shell', 'Post'], operation='union')
model.combine('Body', ['Boxed', 'Bore'], operation='difference')
"""
    lid = """model.prism('Plate', [(-35.8, -25.8), (35.8, -25.8), (35.8, 25.8), (-35.8, 25.8)], 3, center=(0, 0, 1.5))
model.tube('Hole', [(30, 0, -1), (30, 0, 4)], 1.8)
model.combine('Lid', ['Plate', 'Hole'], operation='difference')
"""
    screw = """model.tube('Shank', [(0, 0, -12), (0, 0, 0.5)], 1.5)
model.tube('Head', [(0, 0, 0), (0, 0, 2)], 3)
model.combine('Screw', ['Shank', 'Head'], operation='union')
model.port('drive', (0, 0, 2), (0, 0, 1))
"""
    return ("asm = assembly('Case')\n" + part('box', walls, 'BX_Box.SLDPRT') + part('lid', lid, 'BX_Lid.SLDPRT',
                                                                                   at=(0, 0, 30.1)) +
            part('screw', screw, 'BX_Screw.SLDPRT', at=(30, 0, 33.2)) +
            (part('rib', block(-2, -26, 0, 2, -24, 6), 'BX_Rib.SLDPRT', at=(0, 0, 36)) if rib else '') +
            (part('bridge', block(-3, -40, 0, 3, 40, 4), 'BX_Bridge.SLDPRT', at=(32, 0, 60)) if bridge else '') + """
asm.check.insertion(lid, direction=(0, 0, -1), distance=30, ignore=[(lid, screw)""" +
            (', (lid, bridge)])\n' if bridge else '])\n') +
            "asm.check.access(at=screw.port('drive'), diameter=5, length=80)\n")


async def boxed(output, report, save):
    case = report['box'] = {}
    ok = True
    for label, blocked in (('free', False), ('blocked', True)):
        folder = output / label
        folder.mkdir()
        drafted, built, path = await make(folder, 'Case', box(blocked, blocked))
        case[label] = {'drafted': checks(drafted), 'built': checks(built)}
        save()
        for guess, found in zip(checks(drafted), checks(built)):
            ok = ok and guess['passed'] == found['passed'] == (not blocked)
        way, reach = checks(built)
        if blocked:
            ok = ok and abs(way['first_contact']['still_to_go_mm'] - (42 - 30.1)) < .05 and \
                way['first_contact']['pairs'][0]['b'] == 'rib' and abs(reach['free_length_mm'] - (60 - 35.2)) < .05
        else:
            bites = {item['component']: item for item in reach.get('engagement') or []}
            ok = ok and 'box' in bites and abs(bites['box']['mm'] - (30 - (33.2 - 12))) < .4
            ok = await asked(path, built, case, save) and ok
            # The second box has parts of the same names in a folder of its own: beside the open first one the server
            # refuses it (DOCUMENT_NAME_TAKEN).
            await expert('close_document', {'document_path': str(path)}, True)
    return ok


async def asked(path, built, case, save):
    """The checks of inspect_model on the box as it stands: what sits on what, the empty holes, a wire out of the box and
    the lid pushed in from the side, which its wall stops."""
    text = """asm.check.seating(near=1, holes=True)
asm.check.passage((0, 0, 20), (60, 0, 20), diameter=2, exclude=[screw], name='wire')
asm.check.insertion('lid', direction=(0, 0, -1), distance=30, ignore=[('lid', 'screw')])
asm.check.insertion(lid, direction=(1, 0, 0), distance=100, against=[box], name='sideways')
asm.joint('open', 'lid', axis=((-35.8, 0, 33), (0, 1, 0)))
asm.check.motion('open', angles=[0, -5, -90], ignore=[(lid, screw)])
"""
    found, seconds, answer = await call('inspect_model', {'document_path': str(path), 'expected_revision': 'current',
                                                          'checks': text}, True)
    assert found.get('success'), answer[:3000]
    case['asked'], case['asked_sec'] = found['data'], seconds
    save()
    seats, wire, lid, side, lift = found['data']['checks']
    rows = {row['component']: {item['component']: item for item in row['neighbours']} for row in seats['components']}
    gap = rows['lid']['box']
    case['dirty_after'] = await script(DIRTY, path, path=str(path))
    return (not case['dirty_after'] and seats['passed'] and abs(gap['gap_mm'] - .1) < 1e-3 and not seats['empty_holes'] and seats['holes_seen'] >= 2 and
            wire['passed'] is False and lid['passed'] and side['passed'] is False and
            abs(side['first_contact']['still_to_go_mm'] - 75.8) < .05 and
            found['data']['checks_passed'] is False and lift['passed'] is not None)


CASES = {'mechanism': mechanism, 'gears': gears, 'poses': poses, 'box': boxed}


async def main(output, report, save):
    wanted = [name for name in CASES if not ONLY or name in ONLY]
    outcome = {}
    for name in wanted:
        folder = output / name
        folder.mkdir()
        try:
            outcome[name] = bool(await CASES[name](folder, report, save))
        except AssertionError as exc:
            outcome[name] = False
            report[f'{name}_error'] = str(exc)
        print(name, 'PASSED' if outcome[name] else 'FAILED', flush=True)
        save()
    report['outcome'] = outcome
    report['status'] = 'PASSED' if all(outcome.values()) else 'FAILED'


if __name__ == '__main__':
    ONLY = []
    if '--only' in sys.argv:
        index = sys.argv.index('--only')
        ONLY = sys.argv[index + 1].split(',')
        del sys.argv[index:index + 2]
    run(main, __doc__)
