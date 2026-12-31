"""Live test of the constructors of 6.46.0rc68: on every row a small part is built and the
volume and the extents of every body are compared with its draft; an edit, where a row has one, is compared the same way.
Fillets, chamfers and grooves are not drawn in the draft: their volumes are compared with formulas (EXPECTED).

    python tests/live_constructors.py --output outputs/<new folder> [--only revolve,pattern]

--only takes names of rows or the beginnings of names.
"""
import json
import math
import sys
import traceback

from live_common import call, run
from live_document_state import script
from solidworks_mcp.automation.shape_service import API

MEASURE = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.model_inspection import robust_bbox
result = {}
for body in list(typed(doc, 'IPartDoc').GetBodies2(0, True) or []):
    body = typed(body, 'IBody2')
    box = robust_bbox(body)[0]
    result[str(com_get(body, 'Name'))] = {'volume': body.GetMassProperties(1.)[3] * 1e9, 'box': [box['min'], box['max']],
        'faces': int(com_get(body, 'GetFaceCount'))}
sheets = {}
for body in list(typed(doc, 'IPartDoc').GetBodies2(1, False) or []):
    body = typed(body, 'IBody2')
    sheets[str(com_get(body, 'Name'))] = sum(typed(face, 'IFace2').GetArea() for face in body.GetFaces() or []) * 1e6
print(json.dumps({'bodies': result, 'sheets': sheets}, default=str))
"""
RECT = """profile = model.outline('Profile', 'Front', [('line', (5, 0), (9, 0)), ('line', (9, 0), (9, 3)), ('line', (9, 3), (5, 3)),
    ('line', (5, 3), (5, 0))])
"""
TOP = "{'planar_loop': {'axis': 'Y', 'side': 'max'}}"


def polygon(*corners):
    return ', '.join(f"('line', {a!r}, {b!r})" for a, b in zip(corners, corners[1:] + corners[:1]))


def rect(w, h, x=0, y=0):
    return polygon((x - w / 2, y - h / 2), (x + w / 2, y - h / 2), (x + w / 2, y + h / 2), (x - w / 2, y + h / 2))


def soft(w, h, r, x=0, y=0):
    """A rectangle with rounded corners about (x, y)."""
    a, b, s = w / 2, h / 2, r * (1 - math.sqrt(.5))

    def at(u, v):
        return (round(x + u, 9), round(y + v, 9))
    return ', '.join([f"('line', {at(r - a, -b)}, {at(a - r, -b)})", f"('arc', {at(a - r, -b)}, {at(a - s, s - b)}, {at(a, r - b)})",
                      f"('line', {at(a, r - b)}, {at(a, b - r)})", f"('arc', {at(a, b - r)}, {at(a - s, b - s)}, {at(a - r, b)})",
                      f"('line', {at(a - r, b)}, {at(r - a, b)})", f"('arc', {at(r - a, b)}, {at(s - a, b - s)}, {at(-a, b - r)})",
                      f"('line', {at(-a, b - r)}, {at(-a, r - b)})", f"('arc', {at(-a, r - b)}, {at(s - a, s - b)}, {at(r - a, -b)})"])


SPLINE = "('spline', [(12, 0), (8, 9), (-3, 10), (-13, 3), (-7, -9), (6, -8)], True)"
# name: program, share of the volume the draft may be off (arcs are polygons there), an edit as {old: new} or parameters.
ROWS = {
    'revolve_outline': ("""height = model.parameter('height', 3)
profile = model.outline('Profile', 'Front', [('line', (5, 0), (9, 0)), ('line', (9, 0), (9, height)),
    ('arc', (9, height), (7, height + 1), (5, height)), ('line', (5, height), (5, 0))])
model.revolve('Ring', profile, axis='Y')
model.revolve('Quarter', profile, axis=((-20, 0, 0), (0, 1, 0)), angle=90)
model.revolve('Back', profile, axis=((0, -20, 0), (1, 0, 0)), angle=-60)
""", .003, {'height': 4}),
    'revolve_holes': ("""plane = model.plane('Tilted', origin=(0, 0, 10), normal=(0, 1, 1))
ring = model.outline('Section', plane, [('circle', (12, 0), 4), ('circle', (12, 0), 2)])
model.revolve('Pipe', ring, axis=((0, 0, 10), (0, 1, -1)), angle=200)
""", .006, None),
    'revolve_stations': ("""model.revolve('Cone', [(0, 5), (10, 3)], origin=(1, 2, 3), axis='X', angle=90)
model.revolve('Tray', [(0, 15), (0, 18), (4, 18), (4, 15)], closed=True, axis='Z', angle=45, origin=(0, 30, 0))
model.torus('Seal', 10, 2, center=(40, 0, 0))
model.torus('Elbow', 10, 2, center=(40, 0, 30), axis='X', angle=90)
""", .006, None),
    'pattern_angle': ("""turn = model.parameter('turn', 30, unit='ratio')
tooth = model.rounded_prism('Tooth', 2, 2, 2, 0, center=(10, 0, 0))
model.pattern('Fan', [tooth], count=4, axis='Y', angle=turn)
pin = model.rounded_prism('Pin', 1, 3, 1, 0, center=(20, 0, 0))
model.pattern('Back', [pin], count=3, axis=((0, 0, 0), (0, 1, 1)), angle=-40)
""", 1e-4, {'turn': 25}),
    'pattern_curve': ("""way = model.curve('Way', [(0, 0, 0), (20, 0, 5), (40, 10, 0), (60, 10, 20)])
tread = model.prism('Tread', [(-1, -1), (1, -1), (1, 1), (-1, 2)], 3)
model.pattern('Row', [tread], count=6, along=way)
bend = model.curve('Bend', [(0, 0, 40), (20, 0, 40), (20, 20, 40)], bend_radius=8)
stud = model.rounded_prism('Stud', 2, 2, 2, 0, center=(0, 0, 40))
model.pattern('Shifted', [stud], count=5, along=bend, spacing=7, follow=False)
two = model.rounded_prism('Two', 1, 1, 6, 0, center=(3, 0, 80))
one = model.rounded_prism('One', 2, 1, 1, 0, center=(0, 3, 80))
arc = model.curve('Arc', [(0, 0, 80), (30, 0, 95), (60, 0, 80)])
model.pattern('Pairs', [two, one], count=3, along=arc)
""", 1e-4, {"count=6": "count=4"}),
    'place_keep': ("""block = model.prism('Block', [(0, 0), (6, 0), (6, 3), (0, 5)], 4)
model.place('Copy', [block], frame=model.frame(origin=(20, 0, 0), rotation=(0.1, 0.2, 0.3)), keep=True)
model.place('Shifted', [block], frame=model.frame(origin=(-20, 5, 0)), keep=True)
model.place('Moved', [block], frame=model.frame(origin=(0, 30, 0), rotation=(0, 0, 0.5)))
""", 1e-4, {"(20, 0, 0)": "(25, 0, 3)"}),
    'mirror_plane': ("""plane = model.plane('Slope', origin=(15, 0, 0), normal=(1, 1, 0.3))
block = model.prism('Block', [(0, 0), (6, 0), (6, 3), (0, 5)], 4)
model.mirror('Image', [block], plane=plane)
""", 1e-4, {"origin=(15, 0, 0)": "origin=(18, 0, 0)"}),
    'extrude_along': (RECT + """model.extrude('Boss', profile, along=(1, 0, 2), depth=10)
second = model.outline('Second', 'Front', [('circle', (30, 0), 3)])
model.extrude('Both', second, along=(0, 1, -2), depth=10, until='mid_plane')
plate = model.rounded_prism('Plate', 20, 20, 10, 0, center=(60, 0, 0))
hole = model.outline('Hole', 'Front', [('circle', (60, 0), 2)], )
model.extrude('Drilled', hole, operation='cut', scope=[plate], along=(1, 0, 2), until='through_all')
wall = model.rounded_prism('Wall', 20, 20, 10, 0, center=(90, 0, -5))
stud = model.outline('Stud', 'Front', [('circle', (90, 0), 2)])
model.extrude('Joined', stud, operation='join', scope=[wall], along=(-1, 0, 2), depth=8)
""", .003, None),
    'islands': ("""rings = model.outline('Rings', 'Front', [('circle', (0, 0), 20), ('circle', (0, 0), 15), ('circle', (0, 0), 10),
    ('circle', (0, 0), 5)])
model.extrude('Target', rings, depth=4)
more = model.outline('More', 'Front', [('circle', (50, 0), 20), ('circle', (50, 0), 15), ('circle', (50, 0), 10)])
model.extrude('Drafted', more, depth=4, draft=(5, 'outward'))
slab = model.rounded_prism('Slab', 50, 50, 10, 0, center=(110, 0, 0))
cut = model.outline('Cut', 'Front', [('circle', (110, 0), 20), ('circle', (110, 0), 15), ('circle', (110, 0), 10)])
model.extrude('Engraved', cut, operation='cut', scope=[slab], depth=3)
""", .003, None),
    'outline_twice': (RECT + """model.extrude('Low', profile, depth=2)
plate = model.rounded_prism('Plate', 40, 20, 4, 0, center=(0, 0, 20))
model.extrude('Windowed', profile, operation='cut', scope=[plate], until='through_all')
""", 1e-4, None),
    'sweep_runs': ("""radius = model.parameter('radius', 5)
section = model.outline('Section', 'Right', [('circle', (0, 0), 2), ('circle', (0, 0), 1)])
model.sweep('Pipe', [(0, 0, 0), (20, 0, 0), (20, 20, 0)], section, bend_radius=radius)
bar = model.outline('Bar', 'Right', [('line', (-2, 30), (2, 30)), ('line', (2, 30), (2, 32)), ('line', (2, 32), (-2, 32)),
    ('line', (-2, 32), (-2, 30))])
model.sweep('Frame', [(0, 31, 0), (20, 31, 0), (20, 51, 0), (20, 51, 20)], bar, bend_radius=5)
""", .004, {'radius': 6}),
    'sweep_curve': ("""ring = model.curve('Ring', [(20, 0, 0), (0, 0, -10), (-20, 0, 0), (0, 0, 10)], closed=True)
start = model.plane('Start', curve=ring)
bead = model.outline('Bead', start, [('line', (-1, -1), (1, -1)), ('line', (1, -1), (1, 1)), ('arc', (1, 1), (0, 2), (-1, 1)),
    ('line', (-1, 1), (-1, -1))])
model.sweep('Gasket', ring, bead)
arch = model.curve('Arch', [(0, 40, 0), (20, 55, 0), (40, 40, 0), (60, 45, 0)])
foot = model.plane('Foot', curve=arch)
rail = model.outline('Rail', foot, [('circle', (0, 1), 1.5)])
model.sweep('Arched', arch, rail)
""", .006, None),
    'sweep_space': ("""way = model.curve('Way', [(0, 0, 0), (20, 5, 0), (40, 0, 10), (60, 0, 0)])
start = model.plane('Start', curve=way)
strip = model.outline('Strip', start, [('line', (-2, -1), (2, -1)), ('line', (2, -1), (2, 1)), ('line', (2, 1), (-2, 1)),
    ('line', (-2, 1), (-2, -1))])
model.sweep('Belt', way, strip)
""", .01, None),
    'sweep_surface': ("""drum = model.revolve('Drum', [(0, 20), (40, 20)])
line = model.surface_curve('Line', drum, [(20, 5, 0), (17, 20, 10), (14, 30, 14)])
start = model.plane('Start', curve=line)
bead = model.outline('Bead', start, [('circle', (0, 0), 1)])
model.sweep('Weld', line, bead)
""", .02, None),
    'dome_oval': ("""long = model.parameter('long', 10)
model.dome('Cap', (long, 6), 5, center=(0, 3, 0))
model.dome('Side', (4, 7), 4, center=(30, 0, 0), axis='X')
""", .006, {'long': 12}),
    'scale': ("""tall = model.parameter('tall', 2)
block = model.prism('Block', [(0, 0), (4, 0), (4, 4), (0, 4)], 4)
model.scale('Stretched', block, (1, tall, 3), about=(0, 4, 0))
ball = model.dome('Ball', 5, 5, center=(30, 0, 0))
model.scale('Larger', ball, 1.5, about=(30, 0, 0))
""", .003, {'tall': 2.5}),
    'edge_pieces': (f"""size = model.parameter('size', 1)
plate = model.rounded_prism('Plate', 20, 4, 12, 0)
row = model.pattern('Row', [plate], count=3, step=(30, 0, 0))
model.fillet('Rounded', row, size)
more = model.pattern('More', [plate], count=3, step=(0, 30, 0))
model.chamfer('Bevelled', more, size, edges={TOP})
""", 1e-5, {'size': 1.5}),
    'edge_two_sizes': (f"""wide = model.parameter('wide', 3)
one = model.rounded_prism('One', 20, 10, 12, 0)
model.chamfer('Flat', one, (wide, 1), edges={TOP})
base = model.rounded_prism('Base', 30, 4, 20, 0, center=(60, 2, 0))
post = model.rounded_prism('Post', 10, 10, 8, 0, center=(60, 9, 0))
both = model.combine('Both', [base, post])
model.chamfer('Foot', both, (2, 3), edges={{'between': [base, post]}})
""", 1e-5, {'wide': 4}),
    # Every edge, and the valley of a ramp of 30 degrees: one size fails there (CHAMFER_EDGE_TOO_FLAT).
    'edge_flat': ("""size = model.parameter('size', 2)
box = model.rounded_prism('Box', 20, 10, 12, 0)
model.chamfer('Bevel', box, (size / 2, size / 2))
plate = model.prism('Plate', [(40, 0), (80, 0), (80, 10), (40, 10)], 12)
wedge = model.prism('Wedge', [(60, 9), (80, 9), (80, 21.547), (60, 10)], 12)
ramp = model.combine('Ramp', [plate, wedge])
model.chamfer('Valley', ramp, (size, size), edges={'between': [plate, wedge]})
""", 1e-5, {'size': 3}),
    'edge_two_radii': ("""floor = model.rounded_prism('Floor', 40, 4, 20, 0, center=(0, 2, 10))
wall = model.rounded_prism('Wall', 40, 20, 4, 0, center=(0, 10, -2))
both = model.combine('Both', [floor, wall])
model.fillet('Swell', both, (1, 3), edges={'between': [floor, wall]})
""", 2e-5, {'(1, 3)': '(4, 2)'}),
    'edge_full_round': (f"""slab = model.rounded_prism('Slab', 40, 20, 6, 0)
model.fillet('Nose', slab, full_round=True, edges={TOP})
""", 1e-5, {"('Slab', 40, 20, 6, 0)": "('Slab', 40, 20, 8, 0)"}),
    'edge_loops': ("""plate = model.rounded_prism('Plate', 40, 8, 30, 0)
bore = model.tube('Bore', [(0, -9, 0), (0, 9, 0)], 5)
holed = model.combine('Holed', [plate, bore], operation='difference')
model.fillet('Rim', holed, 1.5, edges={'planar_loop': {'axis': 'Y', 'side': 'max', 'loops': 'inner'}})
second = model.rounded_prism('Second', 40, 8, 30, 0, center=(60, 0, 0))
drill = model.tube('Drill', [(60, -9, 0), (60, 9, 0)], 5)
pierced = model.combine('Pierced', [second, drill], operation='difference')
model.chamfer('Broken', pierced, 1, edges={'planar_loop': {'axis': 'Y', 'side': 'max', 'loops': 'all'}})
""", 1e-5, None),
    'groove_rect': ("""block = model.rounded_prism('Block', 40, 20, 30, 0)
model.groove('Slot', block, [(-9, 10, 0), (9, 10, 0)], width=2, depth=1, profile='rect')
other = model.rounded_prism('Other', 40, 20, 30, 0, center=(60, 0, 0))
model.groove('Curved', other, [(51, 10, 0), (60, 10, 3), (69, 10, 0)], width=1, depth=2, profile='rect')
""", 2e-5, {'depth=1': 'depth=1.5'}),
    'groove_v': ("""block = model.rounded_prism('Block', 40, 20, 30, 0)
model.groove('Seam', block, [(-9, 10, 0), (9, 10, 0)], width=2, depth=1, profile='v')
""", 2e-5, {'depth=1': 'depth=1.5'}),
    'loft_outlines': (f"""w = model.parameter('w', 20)
up = model.plane('Up', origin=(0, 0, 30), normal=(0, 0, 1))
low = model.outline('Low', 'Front', [{rect(40, 20)}])
high = model.outline('High', up, [('line', (-w/2, -5), (w/2, -5)), ('line', (w/2, -5), (w/2, 5)), ('line', (w/2, 5), (-w/2, 5)),
    ('line', (-w/2, 5), (-w/2, -5))])
model.loft('Frustum', [low, high])
round = model.outline('Round', 'Front', [('circle', (60, 0), 10)])
square = model.outline('Square', up, [{rect(30, 16, 60, 0)}])
model.loft('Duct', [round, square])
disc = model.outline('Disc', 'Front', [('circle', (120, 0), 10)])
small = model.outline('Small', up, [('circle', (124, 3), 6)])
model.loft('Cone', [disc, small])
lean = model.plane('Lean', origin=(180, 0, 30), normal=(0, -1, 1), x_dir=(1, 0, 0))
foot = model.outline('FootLine', 'Front', [{soft(24, 20, 4, 180, 0)}])
head = model.outline('HeadLine', lean, [{soft(24, 20, 4)}])
model.loft('Boot', [foot, head])
""", .004, {'w': 26}),
    'loft_three': (f"""mid = model.plane('Mid', origin=(0, 0, 12), normal=(0, 0, 1))
up = model.plane('Up', origin=(0, 0, 30), normal=(0, 0, 1))
a = model.outline('A', 'Front', [{soft(40, 24, 5)}])
b = model.outline('B', mid, [{soft(24, 16, 3)}])
c = model.outline('C', up, [{soft(30, 24, 6)}])
model.loft('Stepped', [a, b, c])
d = model.outline('D', 'Front', [{soft(40, 24, 5, 60, 0)}])
e = model.outline('E', mid, [{soft(24, 16, 3, 60, 0)}])
f = model.outline('F', up, [{soft(30, 24, 6, 60, 0)}])
model.loft('Smooth', [d, e, f], spans='smooth')
g = model.outline('G', 'Front', [{SPLINE.replace('(12, 0)', '(12, 60)').replace('(8, 9)', '(8, 69)').replace('(-3, 10)', '(-3, 70)').replace('(-13, 3)', '(-13, 63)').replace('(-7, -9)', '(-7, 51)').replace('(6, -8)', '(6, 52)')}])
h = model.outline('H', up, [('spline', [(8, 60), (5, 66), (-2, 67), (-9, 62), (-5, 54), (4, 55)], True)])
model.loft('Blade', [g, h])
""", .012, None),
    'keep_radius': (f"""deep = model.parameter('deep', 12)
o = model.outline('O', 'Front', [{soft(40, 24, 5)}])
model.extrude('Block', o, depth=deep, draft=(5, 'outward'), keep_radius=True)
wall = model.rounded_prism('Wall', 60, 40, 30, 0, center=(80, 0, -15))
p = model.outline('P', 'Front', [{soft(40, 24, 5, 80, 0)}])
model.extrude('Pocket', p, operation='cut', scope=[wall], depth=deep, draft=(5, 'inward'), direction=(0, 0, -1), keep_radius=True)
base = model.rounded_prism('Base', 60, 40, 30, 0, center=(160, 0, -15))
q = model.outline('Q', 'Front', [{soft(40, 24, 5, 160, 0)}])
model.extrude('Boss', q, operation='join', scope=[base], depth=deep, draft=(5, 'inward'), keep_radius=True)
""", 3e-4, {'deep': 15}),
    'draft_spline': (f"""o = model.outline('O', 'Front', [{SPLINE}])
model.extrude('Out', o, depth=8, draft=(10, 'outward'))
p = model.outline('P', 'Front', [{SPLINE.replace('(12, 0)', '(52, 0)').replace('(8, 9)', '(48, 9)').replace('(-3, 10)', '(37, 10)').replace('(-13, 3)', '(27, 3)').replace('(-7, -9)', '(33, -9)').replace('(6, -8)', '(46, -8)')}])
model.extrude('In', p, depth=8, draft=(10, 'inward'))
""", .003, None),
    'many_stations': ("""rows = [{'at': 2 * k, 'points': [(-9 - k % 3, -5), (9 + k % 3, -5), (9 + k % 3, 5), (-9 - k % 3, 5)]} for k in range(40)]
model.loft('Ribs', rows)
model.sectioned_solid('Vase', [(3 * k, 10 + 3 * sin(k / 4), 8 + 2 * cos(k / 5)) for k in range(40)], center_xz=(60, 0))
model.tube('Coil', [(100 + 12 * cos(k / 4), 3 * k, 12 * sin(k / 4)) for k in range(40)], 2)
""", .006, None),
    'cut_sheet': ("""box = model.rounded_prism('Box', 40, 20, 30, 0)
box2 = model.rounded_prism('Box2', 40, 20, 30, 0, center=(60, 0, 0))
model.curve('L1', [(-30, 2, -30), (90, 2, -30)])
model.curve('L2', [(-30, 2, 30), (90, 2, 30)])
blade = model.loft_surface('Blade', ['L1', 'L2'])
model.cut_with_surface('Upper', box, blade, keep=(0, 5, 0))
model.cut_with_surface('Upper2', box2, blade, keep=(60, 5, 0))
""", 1e-5, {'keep=(0, 5, 0)': 'keep=(0, -5, 0)'}),
    'planar_island': (f"""o = model.outline('O', 'Front', [{rect(40, 40)}, {rect(20, 20)}, {rect(10, 10)}])
model.planar_surface('Flat', o)
model.rounded_prism('Beside', 10, 10, 10, 0, center=(60, 0, 0))
slant = model.plane('Slant', origin=(120, 0, 0), normal=(1, 0, 1))
rings = model.outline('Circles', slant, [('circle', (0, 0), 20), ('circle', (0, 0), 15), ('circle', (0, 0), 10),
    ('circle', (0, 0), 5), ('circle', (30, 0), 3)])
model.planar_surface('Rings', rings)
""", 1e-5, {rect(10, 10): rect(12, 12)}),
}


# The examples the help gives for these constructors build as they stand.
ROWS.update({f'help_{name}': (API['examples'][name], .01 if name == 'thread' else .004, None) for name in (
    'sweep', 'revolve_outline', 'loft_outlines', 'pattern_along', 'channel', 'on_surface', 'pipe', 'thread')})


def top_fillet(w, h, r):
    """What a fillet of the four edges of a flat rectangle w x h takes: the corners stay mitred."""
    return 2 * (w + h) * r * r * (1 - math.pi / 4) - 4 * r ** 3 * (5 / 3 - math.pi / 2)


def top_chamfer(w, h, inward, down):
    return down * w * h - down / 6 * (w * h + 4 * (w - inward) * (h - inward) + (w - 2 * inward) * (h - 2 * inward))


def round_box(a, b, c, r):
    a, b, c = a - 2 * r, b - 2 * r, c - 2 * r
    return a * b * c + 2 * r * (a * b + b * c + a * c) + math.pi * r * r * (a + b + c) + 4 / 3 * math.pi * r ** 3


def grown_radius(first, last):
    """The mean square of a radius that goes from first to last as a cubic with flat ends."""
    more = last - first
    return first * first + first * more + 13 / 35 * more * more


def spline_length(points):
    from solidworks_mcp.shape_freeform import spline_array
    dense = spline_array(points, False, 256)
    return sum(math.dist(a, b) for a, b in zip(dense, dense[1:]))


SPANDREL = 1 - math.pi / 4                               # the area a fillet of radius 1 takes of a corner
SPANDREL_AT = (10 - 3 * math.pi) / (3 * (4 - math.pi))      # and how far its middle lies from either face
HOLED = 40 * 8 * 30 - math.pi * 25 * 8
# Volumes by formula, of the components the draft does not draw as they are built: {row: {component: f(parameters, edited)}}.
EXPECTED = {
    'scale': {'Larger': lambda p, edited: 2 / 3 * math.pi * (5 * 1.5) ** 3},
    'edge_pieces': {'Rounded': lambda p, edited: 2 * round_box(20, 4, 12, p['size']),
                    'Bevelled': lambda p, edited: 2 * (960 - top_chamfer(20, 12, p['size'], p['size']))},
    'edge_two_sizes': {'Flat': lambda p, edited: 2400 - top_chamfer(20, 12, p['wide'], 1),
                       'Foot': lambda p, edited: 2400 + 800 + 3 * (36 * 1 + 4 * 4 / 3)},
    'edge_flat': {'Bevel': lambda p, edited: 2400 - 84 * (p['size'] / 2) ** 2 + 16 / 3 * (p['size'] / 2) ** 3,
                  'Valley': lambda p, edited: 12 * (400 + 115.47 + p['size'] ** 2 / 4)},
    'edge_two_radii': {'Swell': lambda p, edited: 6400 + 40 * SPANDREL * grown_radius(*((4, 2) if edited else (1, 3)))},
    'edge_full_round': {'Nose': lambda p, edited: 40 * (8 * 16 + 8 * math.pi) if edited else 40 * (6 * 17 + 4.5 * math.pi)},
    'edge_loops': {'Rim': lambda p, edited: HOLED - SPANDREL * 1.5 ** 2 * 2 * math.pi * (5 + SPANDREL_AT * 1.5),
                   'Broken': lambda p, edited: HOLED - top_chamfer(40, 30, 1, 1) - math.pi * ((6 ** 3 - 5 ** 3) / 3 - 25)},
    'groove_v': {'Seam': lambda p, edited: 24000 - 18 * .5 * 2 * (1.5 if edited else 1)},
    'groove_rect': {'Slot': lambda p, edited: 24000 - 18 * 2 * (1.5 if edited else 1),
                    'Curved': lambda p, edited: 24000 - 2 * spline_length([(51, 10, 0), (60, 10, 3), (69, 10, 0)])},
}
# The sheets a part holds at the end with their areas; every other row has none.
# (created, edited)
SHEETS = {'planar_island': {'Flat': (1600 - 400 + 100, 1600 - 400 + 144),
                            'Rings': (math.pi * (400 - 225 + 100 - 25 + 9),) * 2}}


async def measured(path):
    return await script(MEASURE, path)


def drafted(code, parameters=None, expected=None, edited=False):
    """{body: {'volume', 'box'}} of the final components of a draft, and what it only estimates; expected: volumes by
    formula."""
    from solidworks_mcp.shape_draft import draft_components, item_bounds
    from solidworks_mcp.shape_program import run_program
    program = run_program(code, parameters)
    values = {name: item['value'] for name, item in program['parameters'].items()}
    result = {}
    for name, item in draft_components(program).items():
        if item.get('consumed_by') or item.get('solid') is None or item.get('helper'):
            continue
        low, high = item_bounds(item)
        result[name] = {'volume': item['solid'].volume(), 'box': [[float(v) for v in low], [float(v) for v in high]],
                        'estimated': bool(item.get('estimated'))}
    for name, volume in (expected or {}).items():
        result[name]['volume'] = volume(values, edited)
    return result


def sheets_as_planned(name, native, edited=False):
    """What is wrong with the sheets a part holds, or None."""
    planned, found = {key: area[edited] for key, area in (SHEETS.get(name) or {}).items()}, {}
    for key, area in native.items():
        owner = next((item for item in planned if key == item or key.rsplit('_', 1)[0] == item), key)
        found[owner] = found.get(owner, 0.) + area
    good = set(found) == set(planned) and all(abs(found[key] / planned[key] - 1) < 1e-5 for key in planned)
    return None if good else {'planned': planned, 'found': found}


def together(native, name):
    """The volume and extents of the bodies of a component: <name> or <name>_1, <name>_2 ..."""
    import re
    bodies = [body for key, body in native.items() if re.fullmatch(re.escape(name) + r'(_\d+)?', key)]
    if not bodies:
        return None
    low = [min(body['box'][0][i] for body in bodies) for i in range(3)]
    high = [max(body['box'][1][i] for body in bodies) for i in range(3)]
    return {'volume': sum(body['volume'] for body in bodies), 'box': [low, high], 'bodies': len(bodies)}


def compared(draft, native, share):
    """What differs per component; a body whose section may stand turned (estimated) only by its volume."""
    rows, passed = {}, True
    for name, item in draft.items():
        built = together(native, name)
        if built is None:
            rows[name], passed = 'no body', False
            continue
        off = max(abs(a - b) for x, y in zip(item['box'], built['box']) for a, b in zip(x, y))
        part = built['volume'] / item['volume'] - 1
        good = abs(part) <= share and (item['estimated'] or off <= .12)
        rows[name] = {'draft': round(item['volume'], 3), 'native': round(built['volume'], 3), 'off_share': round(part, 5),
                      'extents_off_mm': round(off, 4), 'bodies': built['bodies'], **({} if good else {'passed': False})}
        passed = passed and good
    known = {key for key in native if any(key == name or key.rsplit('_', 1)[0] == name for name in draft)}
    if set(native) - known:
        rows['unexpected'], passed = sorted(set(native) - known), False
    return rows, passed


async def row(name, output, report, save):
    code, share, change = ROWS[name]
    case = report[name] = {}
    path = output / f'C_{name}.SLDPRT'
    built, case['create_sec'], text = await call('execute_model_code', {
        'mode': 'create', 'code': code, 'output_path': str(path), 'observe': False}, True)
    if not built.get('success'):
        case['failed'] = text[:3500]
        return False
    data = built['data']
    case['warnings'] = [item.get('code') for item in data.get('warnings') or []]
    found = await measured(path)
    case['create'], passed = compared(drafted(code, expected=EXPECTED.get(name)), found['bodies'], share)
    case['faces'] = {key: body['faces'] for key, body in found['bodies'].items()}
    wrong = sheets_as_planned(name, found['sheets'])
    if wrong:
        case['sheets'], passed = wrong, False
    save()
    if change is None:
        return passed
    if all(isinstance(text, str) for text in change.values()):         # replacements of text; numbers are parameters
        new = code
        for old, text in change.items():
            assert code.count(old) == 1, old
            new = new.replace(old, text)
        asked, parameters = {'patch': [{'old': old, 'new': text} for old, text in change.items()]}, None
    else:
        new, parameters = code, change
        asked = {'parameters': change}
    edited, case['edit_sec'], text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(path), 'expected_revision': data['revision'], 'observe': False, **asked}, True)
    if not edited.get('success'):
        case['edit_failed'] = text[:3500]
        return False
    case['edited'] = {key: edited['data'].get(key) for key in ('rebuilt_components', 'updated_components', 'edit_mode')}
    found = await measured(path)
    case['edit'], again = compared(drafted(new, parameters, EXPECTED.get(name), True), found['bodies'], share)
    wrong = sheets_as_planned(name, found['sheets'], True)
    if wrong:
        case['sheets_after_edit'], again = wrong, False
    return passed and again


async def main(output, report, save):
    chosen = [name for name in ROWS if not ONLY or any(name.startswith(word) for word in ONLY)]
    results = {}
    for name in chosen:
        try:
            results[name] = bool(await row(name, output, report, save))
        except Exception:
            report.setdefault(name, {})['error'] = traceback.format_exc()[-2500:]
            results[name] = False
        save()
        print(name, 'PASSED' if results[name] else 'FAILED', report[name].get('create_sec'), flush=True)
        if not results[name]:
            print(json.dumps(report[name], default=str)[:1800], flush=True)
    report['results'] = results
    report['status'] = 'PASSED' if results and all(results.values()) else 'FAILED'


ONLY = []
if __name__ == '__main__':
    arguments = sys.argv[1:]
    if '--only' in arguments:
        at = arguments.index('--only')
        ONLY = arguments[at + 1].split(',')
        del arguments[at:at + 2]
        sys.argv[1:] = arguments
    run(main, __doc__)
