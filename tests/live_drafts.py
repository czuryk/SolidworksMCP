"""Live test of what the draft promises and the build must keep.

Grooves of round, rectangular and V section, slots that end at a curved face, a frame thinner than the old limit, a cut
that is meant to split its body, flat caps on loops that are more or less planar, and a slot beside a wall whose corner
a fillet takes away (shape_corners: no warning where the part has nothing, one where a skin of 0.1 mm is left).

    python tests/live_drafts.py --output outputs/<new folder> [--cases label,label]
"""
import math
import sys
from pathlib import Path

from live_common import python, run
from live_tree_edits import BOX, READ, shape

POLY = BOX + """def poly(points):
    return [('line', points[i], points[(i + 1) % len(points)]) for i in range(len(points))]
"""
TOP = "top = model.plane('TopFace', origin=(0, 10, 0), normal=(0, 1, 0))\n"
CYLINDER = "drum = model.revolve('Drum', [(-30, 25), (30, 25)], axis='Y')\n"


def slot_rows():
    """Twelve slots in front of a drum of radius 25: on a plane 30 mm from its axis, over 60 degrees of its skin."""
    loops = []
    for k in range(12):
        x = -11 + 2 * k
        loops.append(f"poly([({x - .5}, -20), ({x + .5}, -20), ({x + .5}, 20), ({x - .5}, 20)])")
    return ' + '.join(loops)


CASES = {
    # A groove 0.7 wide, 0.6 deep, walls 22 degrees: the floor is 0.215 mm wide (END_MISMATCH before).
    'narrow_groove': POLY + "block = box('Block', 60, 20, 40)\n" + TOP +
    "line = model.outline('Line', top, poly([(-25, -.35), (25, -.35), (25, .35), (-25, .35)]))\n"
    "model.extrude('Groove', line, operation='cut', direction=(0, -1, 0), depth=.6, draft=(22, 'inward'), "
    "scope=[block])\n",
    'slots_on_a_drum': POLY + CYLINDER +
    "front = model.plane('Front30', origin=(0, 0, 30), normal=(0, 0, 1), x_dir=(1, 0, 0))\n"
    f"rows = model.outline('Rows', front, {slot_rows()})\n"
    "model.extrude('Slots', rows, operation='cut', direction=(0, 0, -1), "
    "until=('offset_from_face', model.face(drum, direction=(0, 0, -1)), -1.5), scope=[drum])\n",
    'thin_frame': POLY +
    "frame = model.outline('Frame', 'Top', poly([(-50, -30), (50, -30), (50, 30), (-50, 30)]) + "
    "poly([(-48.5, -28.5), (48.5, -28.5), (48.5, 28.5), (-48.5, 28.5)]))\n"
    "model.extrude('Rim', frame, depth=3)\n",
    'split_on_purpose': POLY + "block = box('Block', 60, 20, 40)\n" + TOP +
    "gap = model.outline('Gap', top, poly([(-1, -30), (1, -30), (1, 30), (-1, 30)]))\n"
    "model.extrude('Halves', gap, operation='cut', direction=(0, -1, 0), until='through_all', scope=[block], "
    "expected_bodies=2)\n",
    'vee_on_a_block': POLY + "block = box('Block', 60, 20, 40)\n"
    "model.groove('Panel', block, [(-20, 10, -10), (-5, 10, 4), (8, 10, 6), (22, 10, -8)], width=.8, profile='v', "
    "angle=60)\n",
    'vee_on_a_drum': POLY + CYLINDER +
    "model.groove('Panel', drum, [(-15, 5, 20), (-6, 0, 24.27), (6, -4, 24.27), (15, -5, 20)], width=.8, "
    "profile='v', depth=.5)\n",
}
# A slot 1 mm wide from y = 8 up that stops 0.1 mm short of the wall x = 20: a skin on the plain block, none on the round one.
SLOT = "s = box('S', 1, 30, 60, 19.4, 23, 0)\nmodel.combine('Slotted', [{}, s], operation='difference')\n"
CASES['slot_beside_a_wall'] = POLY + "block = box('Block', 40, 20, 40)\n" + SLOT.format('block')
CASES['slot_in_a_round_corner'] = (POLY + "block = model.fillet('Round', box('Block', 40, 20, 40), 3, edges='all')\n" +
                                   SLOT.format('block'))
SKINS = {'slot_beside_a_wall': ['NEAR_COINCIDENT_CUT'], 'slot_in_a_round_corner': []}
FRAME = 3 * (100 * 60 - 97 * 57)
# Predicted volume of the result in mm3 and how far the part may be off.
VOLUMES = {
    'narrow_groove': (60 * 20 * 40 - .6 * (50 * .7 - .6 * math.tan(math.radians(22)) * (50 + .7) +
                                          4 / 3 * (.6 * math.tan(math.radians(22))) ** 2), .01),
    'thin_frame': (FRAME, .01), 'split_on_purpose': (58 * 20 * 40, .01), 'slot_beside_a_wall': (32000 - 2 * 40, .01)}
SKIN_RAYS = ("import json\nprint(json.dumps({'hits': sum(1 for hit in ray_cast([[19.95, 9, 40]], [[0, 0, -1]]) "
             "if hit)}))\n")
CAPS = (.0005, .002, .005, .01, .02, .04)


def cap(deviation):
    """A strip whose upper rim leaves its plane by deviation, closed by planar_surface (the draft allows 0.05)."""
    ring = [(20 * math.cos(math.radians(a)), 10 + deviation * math.cos(math.radians(2 * a)),
             12 * math.sin(math.radians(a))) for a in range(0, 360, 15)]
    ring = [tuple(round(v, 6) for v in p) for p in ring]
    low = [(x, 0, z) for x, _, z in ring]
    return (f"model.curve('Low', {low}, closed=True)\nmodel.curve('High', {ring}, closed=True)\n"
            "skin = model.boundary_surface('Skin', ['Low', 'High'])\n"
            "model.planar_surface('Cap', skin, at=(20, 10, 0))\n")


async def main(output, report, save):
    ok = True
    for label, code in CASES.items():
        if ONLY and label not in ONLY:
            continue
        case = report[label] = {}
        made, seconds, text = await shape('create', code=code, output_path=str(output / f'{label}.SLDPRT'))
        case['create'] = {'success': made.get('success'), 'seconds': seconds}
        if not made.get('success'):
            case['create']['text'] = text[:2500]
            print(label, 'CREATE FAILED', text[:1500].replace('\n', ' '), flush=True)
            ok = False
            save()
            continue
        state = await python(READ)
        case.update(bodies=state['bodies'], errors=state['errors'],
                    warnings=[w.get('code') for w in made['data']['warnings']])
        volume = sum(item[0] for item in state['bodies'].values())
        good = not state['errors'] and len(state['bodies']) == (2 if label == 'split_on_purpose' else 1)
        if label in VOLUMES:
            want, off = VOLUMES[label]
            case['volume_mm3'], case['wanted_mm3'] = round(volume, 4), round(want, 4)
            good = good and abs(volume - want) <= off
        if label in SKINS:
            # analyze foretells the skin; a ray along -Z through the 0.1 mm beside the slot, 1 mm under the top, finds it.
            foretold, _, _ = await shape('analyze', code=code)
            seen = await python(SKIN_RAYS)
            case['foretold'] = [w.get('code') for w in foretold['data'].get('warnings') or []]
            case['skin_hits'] = seen['hits']
            good = good and case['foretold'] == SKINS[label] and bool(seen['hits']) == bool(SKINS[label])
        groove = ((made['data'].get('components') or {}).get('Panel') or {}).get('groove')
        if groove:
            case['groove'] = groove
        case['ok'] = bool(good)
        ok = ok and good
        print(label, 'ok' if good else 'FAILED', round(volume, 4), case.get('wanted_mm3'), case['warnings'],
              str(groove)[:300], flush=True)
        save()
    if not ONLY or 'caps' in ONLY:
        for deviation in CAPS:
            made, seconds, text = await shape('create', code=cap(deviation),
                                              output_path=str(output / f'cap_{deviation:g}.SLDPRT'))
            error = (made.get('data') or {}).get('error') or {}
            report[f'cap_{deviation:g}'] = {'success': made.get('success'), 'code': error.get('code'),
                                            'details': {k: v for k, v in (error.get('details') or {}).items()
                                                        if k in ('deviation_mm', 'at_mm', 'loop_edges')},
                                            'message': str(made.get('message'))[:300]}
            print(f'cap {deviation:g}', report[f'cap_{deviation:g}'], flush=True)
            save()
    report['status'] = 'PASSED' if ok else 'FAILED'


ONLY = []
if __name__ == '__main__':
    if '--cases' in sys.argv:
        place = sys.argv.index('--cases')
        ONLY = sys.argv[place + 1].split(',')
        del sys.argv[place:place + 2]
    Path('outputs').mkdir(exist_ok=True)
    run(main, __doc__)
