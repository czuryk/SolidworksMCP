"""Application boundary for composing and observing native shape programs."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import time
import traceback
import copy
import shutil
import tempfile
import uuid

from ..shape_program import ProgramError, run_program, apply_patch, changed_line_count
from ..shape_limits import limits, component_budget
from .shape_parametric import (ParametricCompiler, read_record, write_record,
                              observed_revision, global_values, update_native)
from .shape_reconcile import prepare_reconcile,reconcile_native
from ..shape_equations import plan_recipes
from ..shape_checks import program_warnings
from .com_utils import com_get, command_scope, build_scope, read_scope, typed, is_rpc_disconnect
from .runtime import atomic_json_write, PhaseTimer, phase

logger = logging.getLogger(__name__)


def content_rectangle(images, margin=.04, threshold=24):
    """(left, top, right, bottom) around what is drawn in RGB pictures of one size, with a margin; None when nothing is
    drawn or a crop would take less than 5 % away."""
    from PIL import Image, ImageChops
    width, height = images[0].size
    boxes = []
    for image in images:
        background = Image.new('RGB', image.size, image.getpixel((2, 2)))
        difference = ImageChops.difference(image, background).convert('L').point(lambda v: 255 if v > threshold else 0)
        boxes.append(difference.getbbox())
    boxes = [box for box in boxes if box is not None]
    if not boxes:
        return None
    pad = int(max(width, height) * margin)
    left, top = max(0, min(box[0] for box in boxes) - pad), max(0, min(box[1] for box in boxes) - pad)
    right = min(width, max(box[2] for box in boxes) + pad)
    bottom = min(height, max(box[3] for box in boxes) + pad)
    return None if (right - left) * (bottom - top) >= .95 * width * height else (left, top, right, bottom)


def crop_to_content(frame, margin=.04, threshold=24):
    """Crop a captured view to its drawn pixels plus a margin; the frame record follows the file."""
    from PIL import Image
    path = Path(frame['path'])
    with Image.open(path) as source:
        image = source.convert('RGB')
    rectangle = content_rectangle([image], margin, threshold)
    if rectangle is None:
        return frame
    left, top, right, bottom = rectangle
    image.crop((left, top, right, bottom)).save(path)
    frame['crop_px'] = [left, top, right, bottom]
    frame['size_px'] = [right - left, bottom - top]
    if isinstance(frame.get('mapping'), dict):
        # The mapping describes the file at path: the crop moves the centre pixel.
        centre = frame['mapping']['centre_px']
        frame['mapping']['centre_px'] = [round(centre[0] - left, 2), round(centre[1] - top, 2)]
    if frame.get('sha256'):
        frame['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    return frame
from .shape_working_view import focus_bodies, changed_body_names, changed_components

# How a body with kernel faults is repaired (the same advice as the script answer).
KERNEL_REPAIR = ('body_faults(body) in execute_python names the faulty faces; delete_face(faces, mode="patch") '
                 '(python_build) repairs one fault per pass; feature_health(bodies=true) checks again')


SHAPE_INSTRUCTIONS = """Native parametric SolidWorks modeling from a short Python shape program
(mm; Y up, X width, Z depth). A native build takes minutes, a draft about a second: iterate
on the draft, build once.
1. get_model_context: document, revision, parameters, bodies.
2. model_api_lookup("cheatsheet"): the constructors on one page; other topics when needed.
3. Draft: execute_model_code(mode="analyze", code, draft_views=["front","right"]) returns predicted
   extents and silhouettes without SolidWorks. With reference images run compare_reference per
   view; never loosen tolerance.
4. Build once: mode="create" with a new absolute output_path; read views and warnings.
5. Change with mode="edit" and patch=[{old,new}] (or parameters), related changes in one edit;
   mode="revert" undoes it.
6. Verify with inspect_model, compare_reference(source='native') and compare_mesh; deliver
   with export_model.
A part without a shape program (document_editable false) is changed by scripts: expert_tools
execute_python (script_path, args, checkpoint); read model_api_lookup("python") first.
A call longer than the client allows (get_executor_status: client) answers RUNNING with an
operation_id: collect it with wait_operation, do not retry or reconcile. Many failures carry
recommended_actions (the exact next call), the rest error.code and details. Some clients drop
undeclared arguments: use the schema's names. probe_reference measures a reference mesh,
probe_model the built part; expert_tools has the rest.
"""


API = {
    "coordinate_system": {"unit": "mm", "up": "Y", "width": "X", "depth": "Z"},
    "constructors": {
        "model.parameter": "parameter(name, value, *, unit='mm') -> expression (mm or ratio)",
        "model.frame": "frame(*, origin=(0, 0, 0), rotation=(0, 0, 0)) -> Frame; radians, extrinsic X/Y/Z then translation",
        "model.place": "place(name, components, *, frame, keep=False) -> component; consumes inputs; accepts a single component/name or a sequence; keep=True leaves them where they are and makes a moved copy (one body for several places; its numbers are those of the parameters now)",
        "model.sectioned_solid": "sectioned_solid(name, sections, *, center_xz=(0, 0), axis='Y', origin=None, spans='smooth') -> component; sections are (y, rx, rz); axis X: (x, ry, rz), axis Z: (z, rx, ry), heights from origin; a section may add the offset of its centre in the same two directions, (z, rx, ry, cx, cy): a leaning or curved loft axis; spans='linear' gives ruled spans between neighbouring sections instead of one smooth loft; spans='auto' builds one smooth loft and, where SolidWorks rejects it, smooth pieces split at the failing spans (the answer says where: components[name].split_at)",
        "model.loft": "loft(name, sections, *, axis='Z', origin=(0, 0, 0), spans='linear') -> component; polygon sections [{'at': height, 'points': [(a, b), ...]}, ...], 2-64 of them (MANY_STATIONS above 24: time), with the same number of points, vertex k of every section joined to vertex k of the next; (a, b) are the cross directions of the axis (Z: X, Y; Y: X, Z; X: Y, Z) relative to origin. Or outlines [model.outline, ...] on planes of their own (no axis, no origin), with arcs and splines: one loop each, as many segments in all of them and the same way round (SECTION_SEGMENTS, SECTION_REVERSED), segment k joined to segment k; a circle takes the corners of its neighbour (round to square duct); consumed, one in use is copied. spans='linear' ruled spans (a tapering duct), 'smooth' one smooth loft",
        "model.half_space": "half_space(name, point, normal, *, size=None) -> component; a slab on the side of the plane through point that the constant normal points to; combine it as a difference to cut by the plane (one prism and one placement natively, parametric point). size=None (default): the slab covers its targets (the other inputs of the combines that take it, else every body): 2 x the distance from point to the farthest corner of their drafted box + 10 mm, written into the slab. A number: a size x size square around point, size deep (analyze warns PLANE_CUT_PARTIAL when a body reaches past it)",
        "model.plane_cut": "plane_cut(name, component, point, normal, *, size=None) -> component; component minus half_space(name + '_Cut', point, normal): cut a body by an inclined plane without a helper. size=None (default) covers the whole component on the cut side; a number is a square of that size around point, and analyze warns PLANE_CUT_PARTIAL (remaining_mm3, needed_size_mm) when the component reaches past it",
        "model.folder": "folder(path, components=None); folders of the FeatureManager tree: model.folder('Body') puts the components made after it into the folder Body until the next model.folder, 'Wheels/Front' is a subfolder, model.folder(None) ends the folder; model.folder('Lamps', [lamp_l, 'LampR']) puts the listed components into Lamps wherever they are made. Planes and outlines no folder names follow the components that use them. The tree follows the program: the components of a folder that do not follow one another make pieces Name, Name (2) (FOLDER_SPLIT). A folder name is not the name of a component (FOLDER_NAME_TAKEN). Folders change no geometry and no hash: an edit that only changes them rebuilds nothing; topic folders",
        "model.print_settings": "print_settings(target, *, down=None, supports=None, brim_mm=None, min_wall_mm=None) -> None; how the body of a component is printed (export_model, export_print_set, print_check): down the direction that goes onto the bed, e.g. (0, -1, 0) (default: chosen from the flat faces), supports 'tree', 'normal' or 'none', brim_mm the width of a brim, min_wall_mm lets analyze warn of thinner walls (WALL_TOO_THIN). Changes no geometry and rebuilds nothing; topic printing",
        "model.print_group": "print_group(name, members, *, down=None) -> None; several components printed as one object of several colours, e.g. model.print_group('Badge', [plate, letters], down=(0, 0, -1))",
        "model.print_option": "print_option(name, members, *, replaces=(), plate=None, down=None) -> None; components printed instead of others (replaces), as one object on a plate of their own named OPTION; options with the same plate name share one",
        "model.accept_warning": "accept_warning(code, *, component=None, min_gap_mm=None, warning_id=None, reason=None); a known harmless warning leaves warnings (listed in accepted_warnings), e.g. model.accept_warning('NEAR_COINCIDENT_CUT', component='SillGroove', min_gap_mm=0.1)",
        "model.tube": "tube(name, points, radius) -> component with start/end; 2-64 points (x,y,z); two points give an analytic cylinder (1 cylindrical face, 2 planar ends), more points a swept tube",
        "model.pipe": "pipe(name, points, radius, bend_radius) -> a tube along straight runs through 2-64 points with every corner a tangent arc of bend_radius (one sweep of cylinders and tori, a light file; a pipe saved before 6.46.0rc68 keeps its spline faces; BEND_RADIUS_TOO_SMALL, PIPE_BEND_TOO_LONG); path_point/path_tangent as for a tube",
        "model.helix": "helix(name, radius, pitch, turns, wire_radius, *, center=(0, 0, 0), axis='Y', handed='right', start_deg=0) -> a coil: a circle swept along an exact helix (COIL_TURNS_TOUCH when 2 x wire_radius >= pitch)",
        "model.include": "include(path, prefix='', *, only=None, parameters=None) -> the names a shared program file defines (functions, components, numbers) as attributes: skin = model.include('common/skin.py', prefix='Hull_'); skin.body, skin.window(...). The file (absolute, or relative to the file of this program: pass it with code_path) runs inside this program: its components become components of this part, named with prefix; inside the file names go without it. only=[names]: just these and what they are built from. parameters={name: value} replace its model.parameter declarations by numbers or expressions of this program, the others become parameters of this part. The path is plain text. The part keeps the text and hash of the file: get_model_context warns INCLUDE_CHANGED when the file is newer, mode='edit' with parameters={} takes it; INCLUDE_KEPT: the file is gone and the kept text runs. Errors carry include and include_line; INCLUDE_NOT_FOUND, INCLUDE_PATH, INCLUDE_NAME, INCLUDE_LOOP, UNKNOWN_PARAMETER; at most 32 files, 6 deep",
        "model.only": "only(components) -> None: drops every component made so far that the named ones do not need, and frees what a dropped one consumed (one detail of a shared program as a part of its own)",
        "model.grow": "grow(name, component, by) -> a second body like component with every face moved out by `by` mm (in with a negative one): the other side of a joint without writing it twice. Corners stay sharp, radii change by the same amount; component stays as it is and may be consumed already. For prism, rounded_prism, a straight tube, revolve, an extrude of lines, arcs and circles to a depth, and combine, place, mirror, pattern of them (GROW_UNSUPPORTED, GROW_TOO_FAR). Its sizes are numbers at the current parameters; an edit runs the program again",
        "model.piece": "piece(name, cutter, *, clearance=0.2) -> the removable piece a cutter took out of a body, as the only body of this part: the body before the cut inside the cutter, clearance mm smaller on every side of the joint. cutter: a tool of combine(operation='difference') or an extrude(operation='cut') that cuts one body (INVALID_PIECE). Everything the piece does not need is dropped. In a program of its own after model.include of the part it was cut from, or through asm.part_from_program(from_part=, keep=)",
        "model.thread": "thread(name, host, *, radius, pitch, length, depth, center=(0, 0, 0), axis='Y', internal=False, handed='right', profile='round', starts=1, play=0, lead_in=0) -> host with a thread along a helix of radius (the rod or hole surface), depth deep, joined (external) or cut (internal): profile 'round' a coil of wire radius depth (knuckle), 'v60' the 60-degree flanks of a metric thread with a pitch/8 crest (THREAD_FLANKS_TOUCH when too deep for the pitch), 'cosmetic' a SolidWorks cosmetic thread on the round edge of host at center (no geometry, for drawings; THREAD_EDGE_MISSING). starts=2: so many threads side by side (a quick thread; pitch stays ridge to ridge, one turn climbs starts x pitch). play: the gap all round the profile to the thread of the same numbers it runs in; give it to one of the two, usually the nut (0.25 printed). lead_in: mm of a cone at both ends, or a pair (at center, at the far end), 0 for an end at a head",
        "model.relief": "relief(name, host, plane, *, pattern, region, depth=0.5, exclude=(), direction=None) -> host with joints cut by a few features (RELIEF_SLIVER); pattern {'kind': 'brick', 'course', 'brick', 'bed_joint', 'head_joint', 'offset'} | {'kind': 'grid', 'cell_u', 'cell_v', 'joint'} | {'kind': 'lines', 'pitch', 'width', 'angle'}; region (u0, v0, u1, v1) in plane coordinates; exclude: polygons [(u, v), ...] without joints",
        "model.pattern_inlay": "pattern_inlay(name, host, plane, region, depth, *, pattern, colors, clearance=0.0, min_width=0.8, direction=None) -> host with the pocket of region (a box (u0, v0, u1, v1) or a polygon [(u, v), ...] in plane coordinates; pattern {'kind': 'stripes', 'pitch', 'width', 'angle'}, colors [a, b] as rgb or '#rrggbb'); the stripe bodies <name>_A<i> and <name>_B<i> fill it, each with its colour (PATTERN_ISLANDS)",
        "model.footprint": "footprint(name, part, plane='Top', *, bodies=None, offset=0.25, tolerance=0.02) -> an outline of the bodies of another part (absolute path of a part with its .shape.json) projected on plane and grown by offset, for model.extrude; FOOTPRINT_SOURCE_CHANGED in get_model_context when that part changed",
        "model.dome": "dome(name, radius, height, *, center=(0, 0, 0), axis='Y') -> component; spherical cap, center at base, height <= radius; axis X/Y/Z or -X/-Y/-Z points from the base to the apex; radius=(a, b): an oval base, half sizes along the two other axes in the order of the alphabet (Y: X, Z)",
        "model.ellipsoid": "ellipsoid(name, radii, *, center=(0, 0, 0), approximate=False) -> component; exact rz/rx constant, otherwise opt in to approximate",
        "model.variable_tube": "variable_tube(name, points, radii) -> a tube of 2-64 points with a radius at each, one smooth loft",
        "model.rounded_prism": "rounded_prism(name, width, height, depth, corner_radius, *, center=(0, 0, 0), axis='Z') -> component; extruded along axis: Z has width on X and height on Y, Y has width X and height Z, X has width Z and height Y; corner_radius = min(width, height)/2 is a slot (stadium) with true cylindrical ends, a cylinder when width == height; corner_radius = 0 is a plain box",
        "model.prism": "prism(name, points, depth, *, center=(0, 0, 0), axis='Z') -> component; closed polygon of 3-64 (a, b) points relative to center, extruded symmetrically along axis: Z has a on X and b on Y, Y has a on X and b on Z, X has a on Z and b on Y; straight edges, concave outlines allowed, crossing ones rejected",
        "model.fillet": "fillet(name, component, radius=None, *, edges='all', along=None, full_round=False) -> component; native Fillet on every body of the component (one feature per body), consumes it; edges: 'all', {'planar_loop': {'axis': 'Z', 'side': 'max'[, 'loops': 'inner' | 'all']}} (the outer loop of the end face, or the rims of its holes), {'between': [A, B]} (after Booleans the faces are told apart by the draft surfaces of A and B) or {'faces_between': [A, B]}: a face fillet between the faces of A and the faces of B, the valley between two lofts. radius=(r1, r2): from r1 at the low end of the edges to r2 at the high end along the axis along (default their longest way), growing smoothly with flat ends; full_round=True without a radius makes the flat end of a plate (planar_loop) one round. A size that fails reports largest_buildable_mm, found by halving and bisection. Not drawn in the draft",
        "model.chamfer": "chamfer(name, component, distance, *, edges='all') -> component; native 45 degree Chamfer with the same edge selectors, also on several bodies; distance=(a, b): with planar_loop a on the flat face and b down its walls, with between a on the faces of A and b on those of B; (d, d) with any edges, where faces turn by 45 degrees or less at one of them (one size fails there: CHAMFER_EDGE_TOO_FLAT). Not drawn in the draft",
        "model.face_anchor": "face_anchor(host, *, origin, direction) -> deferred attachment; ray-normal plane, constant direction",
        "model.anchored_extrude": "anchored_extrude(name, anchor, profile, depth) -> separate solid; circle/ellipse/rounded_rectangle profile",
        "model.combine": "combine(name, components, *, operation='union', expected_bodies=1, targets=1); operation is 'union', 'difference' or 'intersection'; components is a sequence of components/names, e.g. [body, cutter]; difference subtracts every later component from the first targets components (targets=2: the first two are cut by all the others and each keeps a body); intersection keeps what all of them share, body by body. expected_bodies is an assertion checked after the native Boolean; a union with expected_bodies > 1 joins every connected group by itself. A refused Combine is tried on copies pair by pair: the error names failing_pair and at_mm. Analyze warns UNION_DISCONNECTED_PREDICTED, UNION_INPUTS_TOUCH, CUT_REMOVES_NOTHING, CUT_SPLITS_BODY and CUTTERS_TOUCH_ALONG_EDGE.",
        "model.copy": "copy(name, component) -> component; a second, independent copy of a component in the same place (its whole recipe is built again under the names <name>_<original>); the original stays usable. Use it to cut a detachable part out of a body and keep the body",
        "model.split": "split(name_in, name_out, component, cutter, *, outer_cutter=None) -> (inside, rest); inside = component intersected with cutter, rest = component minus outer_cutter (or cutter). For a removable plate with clearance build the cutter twice, the second one clearance larger, and pass it as outer_cutter. Consumes component, cutter and outer_cutter",
        "model.appearance": "appearance(target, rgb, *, surface_kind=None, bbox=None, transparency=None); colours the faces the target component made (and the components it consumed) after every create and edit; rgb is (r, g, b) 0-255 or '#rrggbb'; surface_kind plane|cylinder|cone|sphere|torus|bspline and bbox ((min), (max)) narrow the faces; a model.split_region target colours the faces inside its outline; later calls win; bodies made by a mirror copy the colour of the mirror-image face. Not part of the program hash: changing colours rebuilds nothing; the answer reports appearance {faces_painted, per_body}",
        "model.part_color": "part_color(rgb, *, transparency=None, look=None) -> the colour of the whole part after every build, one value that every face without a colour of its own (model.appearance) shows: free of charge on thousands of faces. rgb (r, g, b) 0-255 or '#rrggbb'; look 'matte' (a printed filament), 'satin' or 'gloss'; what is not given stays. Rebuilds nothing. Parts already built, one by one or all of an assembly: expert_tools set_part_color",
        "model.surface_patch": "surface_patch(name, host, mask, thickness, *, offset=0, inward=False) -> curved skin; direct unconsumed supported host, consumes mask",
        "model.surface_point": "surface_point(host, *, fraction=0.5, angle=0)",
        "model.path_point": "path_point(host, *, segment=0, fraction=0.5)",
        "model.path_tangent": "path_tangent(host, *, segment=0, fraction=0.5)",
        "model.revolve": "revolve(name, profile, *, center_xz=(0, 0), axis='Y', origin=None, closed=False, angle=360) -> component; profile is (height, radius) stations along the axis from origin; heights must not decrease: two stations at one height make a vertical step (a flat ring face), e.g. [(0, 5), (10, 5), (10, 8), (20, 8)]. With closed=False the outline is closed through the axis (a solid of revolution); closed=True takes the stations as a closed outline that need not touch the axis (ring, bushing). center_xz (default Y axis only) and origin are mutually exclusive: give origin=(x, y, z) together with axis='X'|'Z', or center_xz=(x, z) for the Y axis, never both. profile may be a model.outline (arcs, splines, holes; consumed) in a plane that holds the axis: axis 'X', 'Y', 'Z' through origin or ((x, y, z), (dx, dy, dz)); REVOLVE_CROSSES_AXIS. angle: degrees of the turn, right-hand about the axis (negative: the other way), from the outline, or for stations from the side of +X (axis Y or Z) or +Y (axis X)",
        "model.surface_panel": "surface_panel(name, *, radius, angles, heights, depth, host='cylinder', axis='Y', origin=(0, 0, 0), mode='cut', outline='rect', line_width=None, corner_radius=0, reach=None) -> component; a panel on a cylinder (or sphere) of radius about axis through origin: angles=(a0, a1) degrees about the axis (Y: 0 = +Z toward +X), heights=(h0, h1) along it. outline='rect' is the whole panel (a recess cutter or a raised plate), 'frame' a groove line_width wide centred on the four edges. mode='cut' reaches from depth below the surface to reach (default max(1, 2*depth)) above it: combine it as a difference; mode='raise' stands depth proud and sinks depth/2 into the host: combine it as a union. One line, one component and one node of the 512: natively one sweep of the section along an arc about the axis (a frame: two sweeps and a cut inside the component), no equation-manager entry; an edit of its angles, heights or radius rewrites the curves in place. host='sphere': heights from the sphere centre at origin, inside the inner radius. At most 180 degrees per panel; corner_radius must be 0",
        "model.sweep": "sweep(name, path, outline, *, bend_radius=None) -> component; an outline (holes allowed, consumed) carried along a path: a bead, a rail, a seal, a frame of any section. path: a model.curve or surface_curve (stays), or a list of points: a spline, or with bend_radius straight runs with rounded corners (<name>_Path). The outline lies on a plane through the start of the path, best model.plane(name, curve=path); SWEEP_OFF_PLANE, SWEEP_OBLIQUE, SWEEP_BEND_TOO_TIGHT name what is wrong. A cut or a boss: combine the body. Exact in the draft for a flat path and for runs with bends; along a curve in space the section may stand a little turned in SolidWorks (estimated)",
        "model.torus": "torus(name, radius, tube_radius, *, center=(0, 0, 0), axis='Y', angle=360) -> component; a ring of round section tube_radius whose middle line has radius about axis through center; angle: a part of it from the side of +X (axis Y or Z) or +Y (axis X)",
        "model.scale": "scale(name, component, factors, *, about=(0, 0, 0)) -> component; stretches a component by one factor or by three (along X, Y, Z) about a point that stays where it is; consumes it",
        "model.mirror": "mirror(name, components, *, plane='Right') -> copied component; Right is X=0, Top Y=0, Front Z=0, or a model.plane of your own; components is a sequence of components/names, e.g. [seed] even for one component; solids or sheets (surfaces), not both in one mirror",
        "model.plane": "plane(name, *, origin=None, normal=None, x_dir=None, points=None, fit=None, curve=None, at=0) -> plane (a helper: no body, never consumed, hidden in the part); origin= with normal=, points=(p0, p1, p2) (normal (p1-p0) x (p2-p0)) fit=[3-256 points] (least squares; components[name].fit_rms_mm), or curve=<curve>, at=0..1: square to the curve where that share of its length is done (for the outline of model.sweep). Plane coordinates (u, v) start at origin, at p0 or at the centroid of the fit; u runs along x_dir projected onto the plane, by default along model X projected (-Z for a plane facing X: Front, Top and Right get their sketch axes), with points= from p0 toward p1. Natively three 3D-sketch points and a plane through them; the normal is checked to 1e-6. See topic freeform",
        "model.outline": "outline(name, plane, segments, *, coords='plane') -> outline (a helper) for model.extrude; plane is a model.plane or 'Front', 'Top', 'Right'; segments in order around each loop: ('line', a, b), ('arc', a, mid, b) (through mid), ('spline', points) or ('spline', points, True) (closed), ('circle', center, radius); coords='plane': (u, v) along the plane axes (Front X, Y; Top X, -Z; Right -Z, Y), 'model': (x, y, z) on the plane (OUTLINE_OFF_PLANE beyond 1e-5 mm). A loop closes where a segment ends at its first point (1e-6 mm); several loops are outer loops, holes in them and islands in the holes (an island is one more body of a new extrude). One outline may serve several features: the second gets a copy, <name>_Outline. OUTLINE_OPEN, OUTLINE_CROSSING, OUTLINE_NESTING and INVALID_OUTLINE name the segment. Splines are cubic through the points (chord-length, natural ends; periodic when closed), as SolidWorks draws them",
        "model.curve": "curve(name, points, *, closed=False, bend_radius=None) -> curve (a helper): one native 3D sketch with a spline through 2-256 model points (a line for two); closed=True joins the end smoothly to the start (do not repeat the first point); bend_radius: straight runs instead, their corners rounded by tangent arcs (the path of a pipe), for model.sweep, model.plane(curve=) and model.pattern(along=)",
        "model.port": "port(name, origin, axis, x_axis=None) -> port (a helper: no body, never consumed, hidden in the part); a named coordinate system an assembly mates the part by (component.port(name) in an assembly program, topic assembly): origin (x, y, z) mm, axis the direction of its Z axis (the joint axis), x_axis its X axis projected normal to the axis (default model X projected, -Z for an axis near X). Natively the coordinate system <name>, the axis <name>_Axis along Z and the plane <name>_Plane through the origin normal to Z, built from the 3D sketch <name>_Points and read back (1e-6); INVALID_PORT for a zero axis or an x_axis along it",
        "model.surface_curve": "surface_curve(name, host, points, *, direction=None, max_jump_mm=1.0) -> curve on the live surface of host (one body): the spline through points, sampled about 2 mm apart and projected onto the host at every build, along direction or to the closest point; CURVE_OFF_SURFACE names the points where a projection misses or jumps more than max_jump_mm against its neighbour. components[name].max_projection_mm",
        "model.face": "face(host, *, origin=None, direction) -> face reference (not a component) for an extrude end: the first positive hit of the ray from origin along direction on host, cast again at every build; origin=None starts the ray inside the profile of the extrude that ends there, so the face follows the outline too (FACE_MISS, FACE_AMBIGUOUS on an edge or seam, HOST_CONSUMED once a Boolean took the host)",
        "model.extrude": "extrude(name, profile, *, operation='new', direction=None, depth=None, until=None, draft=None, scope=None, expected_bodies=None, along=None, keep_radius=False) -> component; extrudes an outline along the normal of its plane, direction (a model vector) only picks the side (EXTRUDE_DIRECTION_SIDE_ONLY when it leans); along=(dx, dy, dz) slants the extrude: it runs that way, depth measured that way (blind, mid_plane, through_all; no draft). operation 'new' (no scope; one body per outer loop), 'cut' (scope=[bodies it may cut]) or 'join' (scope=[the one body it merges with]: a touching neighbour stays separate). until: None with depth (blind), 'mid_plane' with depth, 'through_all' (cut only), 'up_to_next' (a boss to the first body ahead that covers the whole outline, a cut through it; topic freeform), ('up_to_body', component), ('up_to_face', model.face(...)), ('offset_from_face', model.face(...), distance[, translate=True]): stops distance mm before the face, a negative distance runs past it (a recess under it). draft=(angle_deg, 'outward' | 'inward'): outward grows the profile away from the plane; keep_radius=True with it: rounded corners keep their radius down to the end (the pocket one cutter makes; blind, one loop of straight sides and tangent arcs; built as a loft to <name>_EndOutline, a cut or join with <name>_Tool and a combine). Consumes the outline and the scope; the result body takes the extrude's name (<name>_1, <name>_2... for several). expected_bodies (cut): how many bodies a cut leaves that is meant to split one (else EXTRUDE_BODY_COUNT; analyze warns CUT_SPLITS_BODY). After the build the side of the change and the end along rays from inside every loop of the profile are checked, the removed volume against the draft where they disagree; one other variant is tried (components[name].extrude.attempts), else EXTRUDE_DIRECTION_UNRESOLVED. The draft is exact for blind, mid_plane and through_all and estimated (rays against the draft solids) for the other ends. See topic freeform",
        "model.boundary_surface": "boundary_surface(name, dir1, dir2=(), *, match=None) -> sheet (a surface body, no solid); a skin through curves: dir1 curves side by side (model.curve, model.surface_curve or one-loop outlines; not consumed, so neighbouring patches share them), all open or all closed and running the same way (SURFACE_CURVE_REVERSED); optional dir2 curves across open dir1 curves, through their ends (BOUNDARY_ENDS_OFF_CURVE when an outer one misses an end) or crossing them in between (BOUNDARY_CURVES_APART). dir1 alone gives the cleanest skin; dir2 across more than two dir1 curves warns BOUNDARY_DIR2_RIPPLE_RISK. match: closed sections with corners are joined corner to corner when their corners correspond, in strips ('corners' forces that, 'auto' leaves the joining to SolidWorks, None decides; SECTION_MATCH_SHIFTED tells when SolidWorks would shift them). Natively a boundary surface; topic surfaces",
        "model.loft_surface": "loft_surface(name, curves, *, guides=(), match=None) -> sheet; a surface loft through profile curves, pulled onto guide curves that cross every profile (LOFT_GUIDE_APART); through the same curves the same skin as boundary_surface (measured: 0.0001 mm); match as in boundary_surface",
        "model.planar_surface": "planar_surface(name, boundary, *, at=None) -> sheet; a flat surface inside an outline (consumed; holes stay open, islands in them are filled), or with at=(x, y, z) a cap on the open edge loop of the sheet boundary nearest to at (the loop must be planar: PLANAR_SURFACE_NOT_PLANAR)",
        "model.offset_surface": "offset_surface(name, source, distance, *, toward=None) -> sheet; a copy of the sheet source moved distance mm (0 or more) along its normals to the side of the point toward=(x, y, z), needed above 0; the source stays",
        "model.knit": "knit(name, sheets, *, solid=True, tolerance_mm=0.05) -> solid, or a sheet with solid=False; knits the sheets (consumed) into one: a closed solid only when they close up (KNIT_NOT_CLOSED names the open edges); KNIT_T_JUNCTION warns where a corner of one sheet lies inside an edge of another",
        "model.thicken": "thicken(name, sheet, thickness, *, toward=None, both=False) -> solid; thickness mm to the side of the point toward=(x, y, z), or thickness mm to each side with both=True; consumes the sheet (one surface body)",
        "model.cut_with_surface": "cut_with_surface(name, target, sheet, *, keep, keep_sheet=False) -> solid; cuts the one-body solid target with a sheet and keeps the side with the point keep=(x, y, z); consumes the target; the sheet may cut more, and the last cut that uses it takes it out of the part (<name>_SheetRemoved) unless keep_sheet=True or model.appearance names it; parts saved before 6.46.0rc68 keep their sheets",
        "model.split_region": "split_region(name, host, outline, *, direction=None) -> region (a helper: no body); a zone of the faces of the one-body solid host: the outline (consumed) projected along direction (from the outline toward the faces; default the side of the outline plane where the host lies) splits the faces it meets (natively a projected split line); model.appearance(region, rgb) colours the faces inside it after every build, also after a Boolean took the host or rebuilt its faces. The host keeps its body and name. SPLIT_OUTSIDE_FACES, SPLIT_DIRECTION_AMBIGUOUS (give direction), REGION_EMPTY; topic regions",
        "model.trim_sheet": "trim_sheet(name, sheet, outline, *, keep, direction=None) -> sheet; trims a sheet by an outline projected along direction (natively a split line and Delete Face): the outline sees the inside of the outline, and the side with the point keep=(x, y, z) stays (a window cut out, or the disc kept). Consumes the sheet and the outline",
        "model.recess": "recess(name, host, outline, *, depth, draft=0, floor='plane', direction=None) -> the recessed host; a niche shaped by outline, depth mm deep along direction (from the outline into the host; default against the outline plane normal). floor='plane': a flat floor depth mm under the outline plane, the outline its shape, walls opening toward the surface at draft degrees (natively the outline moved onto the plane <name>_Floor and cut outward through all with an outward draft: the car body lamp niche); floor='offset': the floor follows the host face depth mm under it, straight walls. Consumes host and outline; topic recipes",
        "model.inlay": "inlay(name, host, outline, *, inset=0.3, thickness=0.8, proud=None, direction=None) -> (host with the pocket, inlay); a separate body in a pocket of host (glass, a lens, an emblem): the pocket follows the face thickness + inset deep (thickness - proud with proud=), the inlay fills it from the floor, thickness thick, its top inset under the face or proud above it. One outline for both: they touch at the walls. Natively a cut to an offset of the face (<name>_Pocket), a boss to the pocket floor (<name>_Blank) and a cut of that to an offset of the floor. Consumes host and outline; topic recipes",
        "model.raised_strip": "raised_strip(name, host, outline, height, *, direction=None) -> strip, a body of its own; height mm proud of the host face inside outline, its underside on the face (a window frame, a trim strip): natively a boss from the outline up to the host body (<name>_Blank) and a cut of it to an offset of the face. The host stays (not consumed); consumes the outline; topic recipes",
        "model.facet": "facet(name, host, outline, *, direction=None) -> the cut host; a flat face: what lies of host on the outer side of the outline plane inside the outline is cut away (natively a cut through all outward from the plane) and the plane becomes a face of host there. Consumes host and outline; RECIPE_REMOVES_MOST when it takes more than half of host; topic recipes",
        "model.on_surface": "on_surface(host, near, direction=None) -> (origin, normal, x_dir), also as .origin, .normal, .x_dir: the point of a body or a sheet nearest to near, or where the ray from near along direction first meets it, with the outward normal (0.1 degrees). Not a component: numbers from the draft at the parameter values of now, for model.plane, model.port, model.tube. Example: p = model.on_surface(hull, near=(30, 40, 5)); pad = model.plane('Pad', origin=p.origin, normal=p.normal, x_dir=p.x_dir). Errors: SURFACE_POINT_ON_EDGE (two faces meet there: give direction), SURFACE_MISSED (nearest names the closest point), SURFACE_UNKNOWN (the draft has only an estimate of the host)",
        "model.channel": "channel(name, host, points, width, depth, *, direction=None, bend_radius=None, ends='round', min_wall=0.8) -> host with a channel (for a wire, a cord, a seal strip) along 2-64 corner points (x, y, z) on one flat face, depth deep into the body; corners rounded by bend_radius on the middle line (default the width, less where runs are short, at least half the width), ends 'round' or 'flat'; run an end past the edge to open it there. One extruded cut of lines and arcs: planes and cylinders, where a tube through points leaves heavy spline faces. direction (into the body) is found from the face. WALL_TOO_THIN names the place where less than min_wall is left beside or under it (0: no check); CHANNEL_NOT_FLAT, CHANNEL_OFF_SURFACE, CHANNEL_BEND_TOO_TIGHT, CHANNEL_BEND_TOO_LONG. Consumes host; nodes <name>_Plane, <name>_Outline",
        "model.surface_holes": "surface_holes(name, host, points, diameter, depth, *, direction=None, above=None) -> the drilled host; round holes square to its surface at the surface points nearest to points (or under them along direction), depth deep. The cutters <name>_Hole1.. start above mm outside (default half the diameter, at least 0.5). HOLES_OVERLAP: two of them are nearer than the diameter. Consumes host",
        "model.groove_run": "groove_run(name, host, rails, *, tolerance_mm=0.004) -> the grooved host; a groove whose section changes along its run and may run out to a point or a line (a seam that closes, a wedge slit). rails: 3 to 24 lines along the corners of the cutter, point k of every rail in station k, neighbouring corners in neighbouring rails; ruled faces between the rails, a flat face at each end that stays open (its corners in one plane): run an open end past the host. Consumes host; internal nodes <name>_Rail<k>, <name>_Side<k>, <name>_Skin, <name>_End1/2, <name>_Cutter; topic recipes",
        "model.groove": "groove(name, host, points, *, width=0.3, depth=None, direction=None, max_piece_mm=15, profile='round', angle=None) -> the grooved host; a groove width mm wide along the spline through points (a panel gap, a parting line), projected onto the live host at every build (along direction or to the closest point), split where the points turn more than 30 degrees and into pieces of at most max_piece_mm: each piece is a sweep cut of a circle width across, its centre on the surface (depth width/2; another depth needs direction and moves the centre along it); profile='v' cuts a V width mm wide at the surface, its walls angle degrees apart (default 90) or depth mm deep; profile='rect' a slot with a flat floor depth mm (default width/2) deep. Consumes host (one body, GROOVE_BODY_SCOPE); estimated in the draft; components[name].groove {pieces, removed_mm3, max_projection_mm}; topic recipes",
        "model.pattern": "pattern(name, components, *, count, step=None, axis=None, center=(0, 0, 0), angle=None, along=None, spacing=None, follow=True) -> copied component; components is a sequence of components/names, e.g. [seed] even for one component; step=(dx, dy, dz) gives the count-1 copies in a row, each moved by one more step; axis='Y' (with center) or axis=((x, y, z), (dx, dy, dz)) gives the count-1 copies spread over a full circle about that axis, or with angle degrees between neighbours (right-hand, negative the other way); along=<curve> sets them along a model.curve or surface_curve, the seeds standing at its start: evenly over it or spacing mm apart, turned with it or (follow=False) only shifted. One native pattern feature instead of count placed components. count includes the seed and is a constant; like mirror the seed stays its own component, so combine both: model.combine('Teeth', [tooth, row])",
    },
    "math": "Symbolic (follow parameters into native equations): + - * /, sin(), cos(), sqrt(), tan() (sin/cos), hypot() (sqrt), radians(), degrees(), pi; of plain numbers they give plain numbers (compare them, abs(), ** in helpers; since 6.44 also sin, cos and sqrt). Numbers only (a parameter expression raises SYMBOLIC_FUNCTION): atan(), atan2(), asin(), acos(), floor(), ceil(), exp(), log(), fabs(), copysign(), e. Branch/loop counts must use constants: model.value(parameter) is rejected because it would freeze a native dependency.",
    "code": "Use the injected model. No imports, classes, with, global or nonlocal. Supported: functions (def, lambda), if/else, for and while loops (the program stops after 50000 executed lines or 50000 while iterations), comprehensions, tuples/lists/dicts, f-strings. Builtins: range (at most 10000 items), len, min, max, abs, round, sum, enumerate, zip, reversed, sorted, any, all, map, filter, divmod, isinstance, float, int, bool, str, list, tuple, dict, set, frozenset, print (into stdout of the answer), ValueError. Math: see topic math. Names and attributes starting with _ are reserved. Booleans of parameter expressions are refused (SYMBOLIC_CONDITION): branch on constants.",
    "parameters": "Native global variables drive parameter dimensions and equation curves; straight sides that follow no parameter are plain lines, which an edit of the program moves. Parameters must be positive; coordinates may be signed. mm and ratio are supported. Full native rebuild needs ForceRebuild3 / Ctrl+Q.",
    "draft": "execute_model_code(mode='analyze', code=..., draft_views=['front','right'], draft_components=[names], draft_directory=None) evaluates the program without SolidWorks in milliseconds. The answer always carries draft {bbox, size, bodies: {name: [min_x,min_y,min_z,max_x,max_y,max_z]}, estimated: [names]} in mm; draft_views adds silhouette images (front, back, right, left, top, bottom; same directions as the native standard views), draft_components adds extents of named components, consumed ones included. Every primitive is a closed mesh from the same formulas as its native recipe (64 segments per circle; a smooth sectioned_solid bulges between its sections as the native loft does: a natural cubic per section parameter over the mean distance between matching points of neighbouring sections, measured to 0.001 mm) and every combine (union, difference, intersection), mirror, pattern and placement is evaluated on these meshes (manifold3d), so extents and silhouettes of bodies with cuts are those of the built part to about 0.05 mm, 1-2 s for a 300-component program (draft.method says which engine ran). Bodies listed in estimated depend on native faces (surface_patch, anchored_extrude) and are upper bounds. predicted_faces foretells the face count of every body (without the faces of fillets and chamfers), record how full the part record gets. warnings predict native failures: TUBE_BEND_TOO_TIGHT (a tube path bends tighter than the tube radius), SURFACE_PATCH_WIDE_MASK (a mask almost as wide as its curved host) and NEAR_COINCIDENT_CUT (a cutter face stops gap_mm short of a parallel face of its body, within 5 degrees and under 0.3 mm: the native body keeps a skin that thin or fails; component is the cutter, body the body, target_component the component whose face bounds the skin, line its program line). compare_reference(image_path, view, code=... | document_path=..., height_mm=None, levels=24, tolerance_mm=1.5, align='bbox'|'origin', source='draft'|'native') compares the model silhouette with a reference image; source='native' with document_path uses the tessellation of the bodies as built instead of the draft: iou, reference_size_mm, model_size_mm, delta_size_mm, worst (levels with the largest deviation: y_mm, reference and model [left, right] extents in mm, delta_left, delta_right, delta_width, or missing), profile (all levels) and an overlay image (red: model outside the reference, blue: reference not covered). height_mm is the real height of the reference silhouette; without it both are scaled to the same height and only proportions are compared. A level passes when the model matches within tolerance_mm at a height within tolerance_mm of the level (model_y_mm reports the height used), so a horizontal edge that is slightly off does not fail the level it crosses. A warning REFERENCE_MATCHES_OPPOSITE_VIEW means the image shows the other side (use left instead of right). With analyze(document_path, patch) the draft shows the effect of a patch before the edit.",
    "lifecycle": "mode='revert' (document_path, expected_revision) restores the saved state before the last edit in seconds, up to three edits back; to=<label or id> restores a state of expert history(document_path), which pins one for good (pin='before RC'); see topic history. States are kept in .solidworks-mcp-history beside the part. analyze is COM-free. create needs a NEW absolute output_path .SLDPRT. edit needs document_path (an open part is activated, a closed one opened) and a fresh expected_revision, plus one of: patch=[{old,new}] exact replacements in the embedded program (preferred: small input, nothing else can change; each old must occur exactly once, else PATCH_NOT_FOUND/PATCH_NOT_UNIQUE before any mutation), code with a complete revised program, or only parameters. A patch or parameter-only edit keeps current native parameter values. analyze with document_path and patch/code returns plan {would_rebuild, would_add, would_remove} without mutation. Answers are compact: revision, parameters, bodies, rebuilt/added/removed components, preserved_count, warnings, timings_ms, rebuild_mode, request_receipt; verbose=true returns the full legacy form. A failed edit restores the saved part and its revision. rebuild_mode forced_twice means SolidWorks left equation curves stale after the first forced rebuild and a second one fixed it; NATIVE_REBUILD_STALE means it did not and the part was restored. request_receipt.replayed=true: this identical request ran before and was answered from its receipt. A repeat runs again (request_receipt.attempt) when nothing would be duplicated: a create that left no file, or the same edit after revert. An identical edit that failed is not run again (message starts with Not executed again): change the program or pass a new idempotency_key. The revision of a saved part does not depend on the spelling of its path.",
    "edit": "Definition edits update existing curves/equations. Topology edits rebuild only affected components and dependent Boolean/Mirror nodes, removing owned obsolete features. Independent IDs survive. New parameters can be added; retain old declarations and units. Unmanaged feature changes are rejected for topology edits. get_model_context reports conditional edit compatibility by default; check_edit_compatibility=True explicitly checks the feature inventory without changing ownership. document_editable means an embedded program is available, not guaranteed edit success. Compiler v2 files retain same-topology editing; v3 ownership metadata is required for reconciliation.",
    "tube_path": "C1 piecewise cubic Hermite interpolation through supplied points; the tangent at an interior point is half the chord between its neighbours, at an end point it is the chord of the end segment; no mesh rings. The path must bend more gently than the tube is thick (warning TUBE_BEND_TOO_TIGHT): space the points evenly and start a tube that seats on a flat face with two points in line with the face normal. variable_tube lofts one circular station per point along the same path.",
    "placement": "Construct in local coordinates, then model.place(name, component_or_list, frame=model.frame(origin=..., rotation=...)). Rotations about world X, Y, Z are applied in that order around (0,0,0), followed by translation. Radians may be ratio parameter expressions. Active rotations require 0 < abs(angle) < 2*pi; active translations cannot start at zero. Keep each active axis nonzero with the same sign for direct native parameter cycling; source edits that change active axes/signs rebuild placement and dependents. An identity frame is useful for points but place rejects a no-op. The compiler creates one fixed axes sketch and at most three equation-driven rotation features plus one translation; no per-point helper geometry. Selected solids move together and are consumed. frame.point/direction can be used without place. Same-topology edits retain IDs. Use resulting components for later operations; shape-family anchors follow single-seed placements, not Boolean faces. SW2026 edge-angle updates may require a second native rebuild after reopening. The compiler detects dimension/feature lag, performs at most one extra native pass and verifies it. Read-only observation/inspection/export reject NATIVE_REBUILD_PENDING; context reports pending values. Standalone angle edits may need a second Ctrl+Q, without Python regeneration.",
    "edges": "fillet(name, component, radius, edges=...) and chamfer(name, component, distance, edges=...) are native features owned by the program: they consume the component, rebuild when geometry upstream changes, and their size is an expression of the parameters. A component of several bodies gets one feature per body. Two sizes: chamfer(name, component, (a, b)), fillet(name, component, (r1, r2), along='X') from r1 at the low end to r2 at the high end; full_round=True rounds the flat end of a plate. Fillets and chamfers are not drawn in the draft. Edge selectors never use face numbers: 'all' (every edge of the body); {'planar_loop': {'axis': 'X'|'Y'|'Z', 'side': 'min'|'max'[, 'loops': 'inner'|'all']}} (outer contour of the planar face that is extreme along the axis, or the rims of its holes); {'between': [A, B]} (edges where faces that came from component A meet faces from component B after a combine; flush faces of the two that a union merges into one bring no edges of A or B alone). A size the kernel cannot build fails explicitly and the edit rolls back; reduce the size or narrow the edge set. The room (probed): with 'all' half the thinnest extent of the body; around a flat face (planar_loop) half the narrow side of that face, whatever the thickness below it, less where the walls slope; an inner corner has no such limit. Exactly half is a full round and builds, more answers FILLET_EXCEEDS_GEOMETRY in analyze. A chamfer of one size fails as a whole when the faces at one of its edges turn by 45 degrees or less (CHAMFER_EDGE_TOO_FLAT): give it (d, d), which 'all' takes too. Changing the selector rebuilds the feature; changing only the size is a definition update.",
    "dependencies": "Boolean inputs become consumed: use the resulting component for later operations. Mirror copies its input. Source geometry edits update dependents; changed operation/seeds/count triggers native dependency reconciliation. The response lists preserved, rebuilt, added and removed components.",
    "face_anchors": "face_anchor(host, origin=..., direction=...) is a lazy attachment descriptor: it creates no standalone construction model and is not a numeric point or Frame. anchored_extrude consumes that descriptor to build a useful separate solid using a native ray, axis, face-intersection point and perpendicular plane. Host must own one body; the first positive hit must identify one trimmed face, away from seams/tangencies. Ambiguous or unsupported native intersections fail explicitly. Origin expressions and profile/depth dimensions follow native parameters after save/reopen without Python regeneration. Direction is constant; source edits changing it or the depth sign rebuild the dependent component. The sketch plane origin follows the intersection; its X/Y axes are native and reported in attachment_frame. Positive depth follows the ray, negative depth reverses it. This is a ray-normal frame, not a tangent plane or a conformal contact surface; use surface_patch for fitted skin/gaps. Circle uses a native circle and diameter equation; ellipse/rounded_rectangle use native equation curves with kernel approximation and no claimed continuous error bound. Live hosts receive first-hit validation after edits and before inspect/observe/export. After downstream Boolean consumption the historical host is unavailable as a final body: native reference types, parent links, plane constraints and point/profile agreement are checked, not a fresh ray through the consumed host. External broken links are rejected even when positions still coincide. Unsupported: parameter-driven ray directions, tangent frames and passing the descriptor to arbitrary point/placement constructors.",
    "ellipsoid": "Default: native ellipse Revolve + scoped constant Z aspect + placement, preserving the exact-target legacy recipe. rz/rx must simplify to a constant. For independently driven Rx/Ry/Rz, use approximate=True: a deformable native ellipse constrained to four meridian guides, apex Sweep, Top Mirror and union. Saved native equations rebuild without Python, including X/Z radius order reversal. This is an approximation: exact declared extents do not certify the surface. No universal or continuous error bound is claimed; check actual faces for fit-sensitive work. surface_point rejects this variant; surface_patch follows its actual B-rep. Component metadata explicitly reports GUIDED_APPROXIMATION.",
    "surface_example": (
        "# Recess and insert with a uniform clearance on a curved host. Create it as written.\n"
        "H = model.parameter('H', 100)\n"
        "Clr = model.parameter('Clr', 0.25)\n"
        "u = H / 100\n"
        "host = model.sectioned_solid('Body', [(0, 20*u, 20*u), (40*u, 20*u, 20*u)])\n"
        "# The mask is a solid that reaches through ONE side of the host (+Z here) and stops inside it,\n"
        "# so it clips exactly one connected patch. inward=True thickens from the surface into the host.\n"
        "pocket_mask = model.rounded_prism('PocketMask', 16*u, 10*u, 30*u + Clr, 3*u,\n"
        "                                  center=(0, 20*u, (40*u - Clr) / 2))\n"
        "pocket = model.surface_patch('Pocket', host, pocket_mask, 4*u + Clr, inward=True)\n"
        "# The insert uses the SAME host surface: one clearance smaller on every side and one clearance\n"
        "# shallower, so the gap is uniform on the walls and the floor. Build both patches before the\n"
        "# host is consumed by the difference.\n"
        "insert_mask = model.rounded_prism('InsertMask', 16*u - 2*Clr, 10*u - 2*Clr, 30*u, 3*u - Clr,\n"
        "                                  center=(0, 20*u, 20*u))\n"
        "insert = model.surface_patch('Insert', host, insert_mask, 4*u, inward=True)\n"
        "model.combine('Carved', [host, pocket], operation='difference')\n"
        "# Check: inspect_model(body_pairs=[{'id':'fit','a':{'body':'Carved'},'b':{'body':'Insert'},\n"
        "#        'min_clearance_mm':.20,'max_clearance_mm':.30}])\n"),
    "surface": "Worked example: topic surface_example. offset > 0 moves the patch outward from the host surface, offset < 0 inward; thickness then grows outward, or into the host with inward=True. For an emboss use an outward patch that overlaps the host slightly (negative offset) and combine union. surface_patch follows actual curved B-rep faces on sectioned_solid/revolve/dome/ellipsoid, including native edits. Host must be a direct, unconsumed sectioned_solid/revolve/dome/ellipsoid (not place/combine). Host and mask must each own one body; clip exactly one connected patch. Use a rounded_prism or composed solid as the mask, reaching through the desired side of the host. Planar faces are excluded. Offset and thickness are normal distances, not a Z translation. For a recess use an inward patch and combine difference; for emboss use overlapping offset and combine union. Complex offsets can fail in the native kernel and roll back. surface_point is an analytic anchor for declared round/elliptical families and their placements; it is not a general face query.",
    "observation": "observe_model(directory, document_path, expected_revision, components=None, views=None, width=1000, sections=None, flat=False, overwrite=False). views mixes standard names (front, back, left, right, top, bottom, isometric) with custom cameras {name, direction:[x,y,z], up:[x,y,z]}: direction is the look direction from the eye into the model (front is [0,0,-1], right is [-1,0,0], a three-quarter view [0.574,-0.14,-0.819]); up defaults to [0,1,0]. flat=true writes <directory>/<view>.png instead of a random subfolder and refuses existing files unless overwrite=true. Use fresh context identity. Native images share one camera scale, preserve camera settings, and carry revision/configuration, captured/delivered image hashes and dimensions. Components frame a local region with surrounding model context, not isolated bodies. Facts include exact native extents (IBody2.GetExtremePoint checked against the body's tessellation; the views are framed on them), mass properties and surface types. Optional sections [{component,center:[x,y,z],normal:[x,y,z],samples:16,expected_radius:5,tolerance_mm:.01}] use body-scoped native rays; center must be inside. Radius check is sampled evidence, not continuous circularity or resemblance acceptance. A Sweep may contain B-spline surfaces even for a circular section.",
    "reference_measurements": "measure_reference(image_path, queries, projection='unknown', calibration=None, annotation_directory=None). COM-free visible raster extents in explicit pixel regions. Query {id,kind,region:[left,top,right,bottom],y?,visibility?,expected_mm?,tolerance_mm?,color?,color_tolerance?}; color=[r,g,b] measures only the pixels of that colour (an eye, the teeth) instead of everything off the background, ignoring lines thinner than 3 px; kinds bbox/center/aspect_ratio/width_at_height/depth_range, y required for row measurements. Right/bottom exclusive. Metric scale {pixel_distance,length_mm,origin_px?} requires declared orthographic view. With expected_mm (width/height/center_x/center_y from the program) and tolerance_mm each measurement returns check {measured_mm, delta_mm, passed}; passed is true/false, or null when occluded, uncalibrated, clipped by the region or without tolerance. Before delivery: list 5-10 identifying elements, measure each on every approved view in one batch, compare with the program sizes and report the deviations; when one size differs between two views by more than the tolerance, report that to the user instead of averaging. Depth needs Right; hidden boundaries remain unknown. Not needed to start the first volume. Default simple uniform-background segmentation does not identify semantic parts; approximate intervals describe raster sensitivity, not manufacturing tolerance.",
    "execution": "CAD tools run serially on one STA owner. How long one call may wait depends on the MCP client (get_executor_status: client.transport). Claude Code as the direct client (clientInfo claude-code: the server registered in Claude Code's own MCP config), Kiro (clientInfo kiro: a 24 h request timeout per tool call) and clients named in SOLIDWORKS_MCP_LONG_WAIT_CLIENTS wait SOLIDWORKS_MCP_LONG_WAIT_SEC (600 s) by default and up to SOLIDWORKS_MCP_MAX_WAIT_SEC (1200 s): a build or export comes back in one call. In the Claude desktop app (local-agent-mode-*) a call waits 115 s and up to 170 s when it asks, since version 19.39161 of the app (SOLIDWORKS_MCP_APP_WAIT_SEC sets both); an older version cut every call at 60 s and restarted the MCP server, which orphans the running operation, so there, as for an unknown client, a call waits at most SOLIDWORKS_MCP_SYNC_WAIT_SEC (45 s). A longer wait_sec or execution_timeout_sec is shortened to client.max_wait_sec. A client that gives up a call for time (\"Request timed out\") is remembered with its version (client.transport.gave_up): its calls wait less from then on. SOLIDWORKS_MCP_LONG_WAIT=1 or 0 forces long waits on or off for every client. MCP progress notifications go out at least every 10 s while a call waits. A wait never bounds COM execution. A longer operation keeps running and the call returns success with status RUNNING, operation_id, elapsed_sec and stage: call wait_operation(operation_id) until it returns the original tool result, views included. This is not an error: do not retry, and reconcile_session is not needed; continue with the revision from that result. While an operation runs, here or in another MCP server process, further CAD calls keep their place: QUEUED with an operation_id of their own, queue_position and running_now is no error either, the call runs by itself and wait_operation collects it (queued_ms says how long it stood; cancel_operation withdraws it; NOT_COLLECTED after 30 minutes without a wait; CAD_SESSION_BUSY only for a full queue, a restart, or another process that keeps SolidWorks longer than SOLIDWORKS_MCP_QUEUE_WAIT_SEC, 3600). session_lease keeps other sessions out while you work: every call that changes documents then needs lease_token (SESSION_LEASED without it), reading needs none. COM-free tools (wait_operation, get_executor_status, get_request_status, model_api_lookup, measure_reference, analyze, compare_reference with the draft source) keep working. Waiting or client cancellation never cancels or alters the operation. Only a really unknown outcome quarantines CAD until reconcile_session(operation_id): the owning MCP process exited (get_executor_status reports owner_alive=false), a native client was killed, a UI watchdog abandoned the call, or a failed mutation could not confirm its rollback. An orphaned/killed native client additionally needs a verified SolidWorks restart. No automatic retry or delivery acceptance. Public MCP shape mutations derive durable keys automatically; optional idempotency_key binds tool/document/starting revision/payload. Identical retries return historical results only when the saved file, native clean state, configuration and model identity still match; a create that left no file and a completed request whose document is back at its starting state (after revert) run again instead, and an identical edit that failed answers Not executed again. Conflicts and unknown receipts never execute. get_executor_status also reports server.version, code_changed_since_start (reconnect the MCP server) and SolidWorks memory; after a SOLIDWORKS_MEMORY_HIGH warning run expert_tools restart_solidworks with save_unsaved=true. get_request_status is COM-free. Explicit keys on legacy mutations and plan_id require document_path/expected_revision. Raw ui_guard runs a UI-only isolated monitor on the same STA operation; automatic Modify recovery requires an active tracked com_get call, exact operation identity and expected dialog text.",
    "delivery": "export_model(document_path, expected_revision, directory, expected_bodies=None, deviation_mm=.02, mesh_cleanup=none|bounded, diagnostics_directory=None, replace=False, max_bodies=64). A part of more than 64 bodies is refused (INVALID_BODY_SET names its count) unless max_bodies raises the limit (up to 1000; 70 bodies took 6.7 s): every body is still checked and written. New directory, or replace=true to republish atomically over a directory that holds only an earlier export_model delivery (any other existing directory is refused with OUTPUT_EXISTS). Per-body files are stl/<BodyName>.stl: stable across rebuilds and body reordering. The meshes are SolidWorks' own: one SaveAs of the whole part to 3MF (Custom quality: deviation_mm and 10 degrees) gives every body, recognised by its extents and volume (stl_batch in the answer: seconds, matched bodies); a body without a fitting mesh, or whose mesh fails the checks, is saved as STL from all its faces. The system STL and 3MF options are set once, journaled on disk and restored, and the selection is given back. All visible solids, saved clean source. Checked native bytes, kernel/extrema, STEP units/body counts, closed oriented STL topology and volume. Strict default mesh_cleanup=none preserves raw tessellation. Opt-in bounded cleanup welds sub-resolution seams (maximum displacement .00006 mm), removes at most ten collapsed facets and flips at most 64 inconsistent facets, with tighter count-relative limits. It refuses open/nonmanifold edges, duplicate facets and multiple shells; valid raw hollow meshes pass unchanged. The unchanged structural validator checks the written float32 STL. Raw STL, hashes and every changed facet are retained in the delivery audit. A rejected STL is kept in diagnostics_directory, or by default in a new temporary folder (details.diagnostics_directory); no partial delivery. A bbox rejection names every axis and side (inspection.bbox_deltas_mm), the worst one with the STL vertex and the native point, the face and component there and the likely cause (details.location: NATIVE_EXTENT_SUSPECT, STL_BEYOND_NATIVE_EXTENT or STL_SHORT_OF_NATIVE_EXTENT). A part of a program that was saved outside this server since its last edit is compared whole with the program: PART_CHANGED_BY_HAND names features, curves and parameters that differ (the files are right; the next edit would stop there or take them back). Native geometry is never repaired. Likeness, native parameter cycles, clearances, self-intersections and print-process readiness remain separate checks.",
    "inspection": "inspect_model(document_path, expected_revision, components=None, sections=None, precision=summary|delivery, body_pairs=None, printability=None). Extents are exact in every precision (IBody2.GetExtremePoint checked against the body's tessellation, an extreme it missed is climbed on its face: bbox_method GetExtremePoint+tessellation, bbox_uncertainty_mm, extent_disagreements), the same numbers as get_model_context and the edit answer. printability=true or {min_wall_mm: 1.2, up: 'Y', contact_tolerance_mm: 0, accept: [...]} measures the built bodies: support {stable, margin_mm (distance of the centre of mass from the footprint edge, negative outside), tip_angle_deg, contact_area_mm2, resting_bodies, near_resting_bodies [{body, gap_mm}] (bodies up to 2 mm above the plate that do not count), resting_within_tolerance} for the assembled model standing on its lowest faces; contact_tolerance_mm counts every vertex that close to the plate, so a body touching it with an edge or kept a print clearance above it joins the footprint. walls [{body, min_thickness_mm, at_mm, thin_area_mm2, thin_spots: [{at_mm, thickness_mm, area_mm2, facing_cos}], accepted_spots, sharp_edge_area_mm2, sharpest_edge, passed}]. A wall is where the far surface normal (B-rep normal at the hit point) is within 35 degrees of parallel and the sample is at least 0.1 mm from a face edge; wedges at edges are only counted in sharp_edge_area_mm2. accept: [{body | component | bbox: [[x,y,z],[x,y,z]], min_mm, label}] allows thin places meant to be thin (decorative relief): spots at least min_mm thick in that scope move to accepted_spots and do not fail; a component scope is its drafted extent. passed=false needs a thin place two walls wide, or a smaller one under half the wall; passed=null marks lesser thin places: read thin_spots. overhangs [{body, needs_support, overhang_area_mm2, overhang_percent, resting_on_bodies_mm2, spots: [{at_mm, area_mm2, height_mm, from_vertical_deg, support_on, support_body, support_height_mm}], undercut_area_mm2}] (V5, 6.46.0rc23): the down-facing surface that leans more than overhang_deg (45) from the vertical and is off the plate (within contact_tolerance_mm), connected facets one spot; a facet resting on another body of the model (an insert on its pocket floor) needs none (resting_on_bodies_mm2, 6.46.0rc37); support_on is 'part' when a ray straight down from the spot meets the body itself or another body (support_body; an undercut: support trapped under the part), else 'plate'. smoothness={bodies, grid (12), edges (true)} (V3, 6.46.0rc24) adds per curved face its curvature range and ripples (sign changes of the mean curvature on a grid) and per edge how its two faces meet (corner, kink: not quite tangent, tangent: G1 with a curvature jump, smooth; one call takes up to 5000 faces); the same as smoothness() of python_build. No images or CAD entities. precision=delivery adds native kernel (Check3) and feature health; it is cached per revision beside the part (delivery_check.cache hit/partial/miss) and export_model reuses it; after an edit only bodies whose geometry changed are checked by the kernel again. body_pairs is an optional batch of up to eight queries; see body_pairs for exact references, limits and tri-state acceptance.",
    "body_pairs": "inspect_model(..., body_pairs=[{'id':'fit','a':{'component':'Socket'},'b':{'body':'Insert'},'min_clearance_mm':.20,'max_clearance_mm':.30}]). Each endpoint names exactly one existing body or an unconsumed single-body component; multiple-body components need an explicit body. Pairs are independent of the components framing filter. Measures global boundary_distance_mm and intersection_volume_mm3 on real native solids, without selecting entities or creating features. OVERLAP includes containment and coincident solids, even when surface distance is positive; clearance_mm is then zero. SEPARATED or CONTACT_OR_NEAR requires successful distance and Boolean evidence. CONTACT_OR_NEAR uses a reported 1e-5 mm numeric threshold, not a manufacturing tolerance or proof of bonded support. Any unknown measurement preserves null fields and structured errors; clearance_check.passed is true/false/null. Top-level tool success means the inspection returned, not that every criterion passed. Optional min/max bounds test the global minimum clearance, not maximum local separation or uniform mating fit. Any positive intersection volume fails a clearance criterion, even when clearance_mm is zero and the numeric bounds include zero. For intentional overlaps, omit clearance bounds and inspect relation and intersection_volume_mm3. Operations2 uses only temporary copies, checks kernel/error/volume, and disambiguates empty near-contact intersections with a cut. No mesh fallback, measurement rounding or geometry repair. Thin walls, self-intersections, local clearances and print readiness are separate checks.",
    "working_view": "Shape construction frames each completed component automatically; create finishes with the whole model, edit frames changed live bodies. Camera failures are warnings, not geometry rollback. observe_model restores this working camera after capture. Expert/raw edits use zoom_to before a local edit and after an extent change; sketch tools already fit automatically.",
    "workflow": "Recommended order; every step is one tool call. (1) get_model_context. (2) model_api_lookup('cheatsheet') and 'pitfalls'; single topics when needed. (3) Decide volume families from the references: a Front/Right pair explains volume better than many local measurements. (4) Write the whole program with a few named parameters and draft it: execute_model_code(mode='analyze', code=..., draft_views=['front','right']) costs milliseconds and returns predicted extents per body, silhouette images and warnings about a tube that bends too tightly or a surface patch mask that is too wide; nothing is built. (5) With reference images run compare_reference(image_path, view, code=..., height_mm=<real height>) for each orthographic view: it returns IoU and a level table of left/right extents with deviations in mm, worst first, and an overlay image. Fix reliable proportion mismatches. If a mismatch follows a documented draft limitation (estimated bodies or unsupported cuts), record it and verify it natively after building. Do not loosen tolerance to pass the draft; keep the agreed tolerance for the final native check. (6) Build once: mode='create' with a new absolute output_path (minutes; a RUNNING answer is collected with wait_operation). (7) Look at the returned native views and warnings; correct with mode='edit' and patch=[{old,new}], batching related changes because every edit costs a full native rebuild; analyze with document_path and patch previews the rebuild plan and the new draft. mode='revert' restores the state before the last edit. (8) Check fits numerically: inspect_model(body_pairs=[...]) for clearances, precision='delivery' for exact extents and kernel health, printability=true for support (stable, margin_mm, tip_angle_deg) and the thinnest wall per body. Unless told otherwise assume FDM with a 0.4 mm nozzle. Design every piece in its print orientation and within the printer bed: faces looking down more than 45° from vertical and long bridges need support, so chamfer them, bring them into one plane, split the piece or move the feature. (9) Before delivery repeat compare_reference(document_path=..., source='native') per approved view and report the table (element or level, reference, model, deviation); report a size that differs between two views instead of averaging it. (10) export_model to a new directory (replace=true to republish). With a 3D reference (STL/OBJ/PLY) measure it with probe_reference (render, sections, height_map, fit) before modelling a detail, and after building run compare_mesh: its findings (turned faces, missing details, moved creases) show what distances hide (topic mesh_reference). Do not create probe parts to learn extents or proportions: the draft answers that. Do not judge likeness from screenshots alone.",
    "pitfalls": "Known behaviour that costs a probe part when unknown. (1) sectioned_solid with three or more sections is ONE smooth loft: it bulges between sections (the draft shows the native bulge; uneven stations bulge most); use spans='linear' for ruled spans, or revolve for round straight segments. (2) A consumed component (input of combine, place, fillet, chamfer, mask of surface_patch) has no body: inspect_model and observe_model address the resulting component; get_model_context(components=[name]) shows consumed_by. (3) Faces: a two-point tube is an analytic cylinder; a tube through three or more points, a guided ellipsoid and equation-curve profiles produce B-spline faces; rounded_prism corners smaller than the full round are B-spline strips, the full round (slot) is cylindrical. (4) place rotates about world X, then Y, then Z around the origin, then translates; a primitive that only needs another direction should use axis= instead (rounded_prism, revolve, dome, sectioned_solid). (5) The standard Right view looks from +X toward -X; Front looks from +Z; Left from -X. (6) get_model_context, inspect_model, observe_model and export_model report the same extents: IBody2.GetExtremePoint checked against the tessellation of the same body (bbox_method GetExtremePoint+tessellation, bbox_uncertainty_mm). GetExtremePoint alone can miss an extreme next to a trim or groove edge by tenths of a millimetre; NATIVE_EXTENT_DISAGREES (create/edit) and extent_corrections (get_model_context) say where, and the boxes already carry the corrected value. (7) Every edit costs a full native rebuild (about 15-20 s on a 300-component, 1200-feature part) plus checks of a few seconds; the first edit after a server start also plans the recipes once (about 7 s). observe=false (or []) skips the views and the camera framing, 30-60 s on such a part. Batch related changes into one patch. (8) An operation longer than one call returns status RUNNING: collect it with wait_operation, do not retry. (9) Driven placements cannot start at zero: use a literal 0 for a fixed axis. (10) SolidWorks cannot open two documents with the same file name: give probe parts distinct names. (11) SolidWorks picks loft connectors on screen: the compiler turns and frames the camera while it selects the sections of sectioned_solid and variable_tube, then restores it. (12) Repeat a body with model.pattern (one native feature) instead of a loop of placed copies; for a peg and socket, flush insert, hinge, collar or hollow cup start from model_api_lookup('templates'). (13) A tube path must bend more gently than the tube is thick: tangents at interior points are half the chord between their neighbours, so a short segment next to a long one turns sharply. analyze, create and edit warn with TUBE_BEND_TOO_TIGHT (min_bend_radius_mm, tube_radius_mm, between_points); such a sweep may build and then fail when a parameter scales the model. Start a tube that must seat on a flat face with two points in line with the face normal, well apart. (14) surface_patch with a mask almost as wide as its curved host leaves slivers where the mask walls leave the surface at a shallow angle, and pocket and insert both end at the back plane of the mask: keep the mask under about 0.7 of the host radius, or build a wrapped inlay as a ring intersected with a sector (template curved_inlay). (15) The draft subtracts a plain box that covers one whole side of its target and clips intersections to a box mask exactly; other cuts, patches and masks stay listed in estimated. A straight cone that the native silhouette shows as an hourglass is a twisted loft: report it. (16) A create that failed leaves no file: the same call can be repeated as it is. An identical edit that failed is answered from its receipt (message starts with Not executed again); change the program or pass a new idempotency_key to run it once more. After mode=revert the same edit runs again.",
    "examples": {
        "parameters": "H = model.parameter('H', 100)\nClr = model.parameter('Clr', 0.25)\nu = H / 100\nmodel.dome('Cap', radius=.2*H, height=.1*H, center=(0, .5*H - Clr, 0))",
        "sectioned_solid": "model.sectioned_solid('Hull', [(0, 12, 9), (30, 16, 11), (40, 8, 6)], spans='linear')",
        "revolve": "model.revolve('Knob', [(0, 6), (4, 6), (6, 3), (14, 3)], axis='Z', origin=(0, 20, 10))\nmodel.revolve('Step', [(0, 5), (10, 5), (10, 8), (20, 8)])",
        "surface_panel": "body = model.revolve('Body', [(40, 35.5), (120, 35.5)])\nlines = model.surface_panel('PanelLines', radius=35.5, angles=(-20, 20), heights=(60, 80), depth=0.35, outline='frame', line_width=0.6)\nrecess = model.surface_panel('Recess', radius=35.5, angles=(40, 70), heights=(90, 100), depth=0.5)\nmodel.combine('Shell', [body, lines, recess], operation='difference')",
        "dome": "model.dome('Cap', radius=12, height=8, center=(0, 40, 0))",
        "ellipsoid": "model.ellipsoid('Eye', (5, 4, 4), center=(6, 50, 9))",
        "tube": "model.tube('Pin', [(0, 0, 0), (0, 0, 20)], 5)\nmodel.tube('Hose', [(10, 40, 0), (16, 30, 2), (15, 18, 0)], 2.5)",
        "variable_tube": "model.variable_tube('Horn', [(0, 60, 0), (4, 70, 0), (10, 76, 0)], [3, 2, 1])",
        "rounded_prism": "model.rounded_prism('Panel', 30, 18, 4, 3, center=(0, 20, 8))\nmodel.rounded_prism('Slot', 28, 12, 10, 6, center=(0, 0, 5))",
        "prism": "model.prism('Bracket', [(0, 0), (30, 0), (30, 6), (6, 6), (6, 24), (0, 24)], 10)",
        "place": "seed = model.dome('CupSeed', radius=5, height=5)\nmodel.place('Cup', [seed], frame=model.frame(origin=(16, 80, 0), rotation=(0, 0, -pi/2)))",
        "combine": "a = model.dome('A', 8, 6)\nb = model.tube('B', [(0, 2, -12), (0, 2, 12)], 2)\nmodel.combine('Bored', [a, b], operation='difference')",
        "mirror": "arm = model.tube('ArmL', [(12, 40, 0), (20, 20, 0)], 3)\nmodel.mirror('ArmR', [arm], plane='Right')",
        "pattern": "plate = model.rounded_prism('Plate', 60, 12, 4, 2, center=(0, 0, 2))\ntooth = model.prism('Tooth', [(-2, 0), (2, 0), (0, 5)], 4, center=(-24, 6, 2))\nrow = model.pattern('Row', [tooth], count=7, step=(8, 0, 0))\nmodel.combine('Rack', [plate, tooth, row])\nstud = model.tube('Stud', [(12, 0, 30), (12, 6, 30)], 2)\nmodel.pattern('Studs', [stud], count=6, axis='Y', center=(0, 0, 30))",
        "fillet": "plate = model.rounded_prism('Plate', 30, 20, 6, 2, center=(0, 0, 3))\nmodel.fillet('PlateRim', plate, 1.5, edges={'planar_loop': {'axis': 'Z', 'side': 'max'}})",
        "chamfer": "pin = model.tube('Stud', [(0, 0, 0), (0, 12, 0)], 3)\nmodel.chamfer('StudBevel', pin, 0.5)",
        "surface_patch": "see topic surface_example",
        "fit_with_clearance": "Clr = model.parameter('Clr', 0.25)\npeg = model.tube('Peg', [(0, 0, 0), (0, 10, 0)], 3)\nblock = model.rounded_prism('Block', 20, 8, 20, 2, center=(0, 4, 0), axis='Y')\nhole = model.tube('Hole', [(0, -1, 0), (0, 10 + Clr, 0)], 3 + Clr)\nmodel.combine('Socket', [block, hole], operation='difference')",
        "extrude": "box = model.rounded_prism('Box', 60, 40, 20, 0, center=(0, 10, 0), axis='Y')\nfloor = model.plane('Floor', origin=(0, 12, 0), normal=(0, 1, 0))\nlamp = model.outline('LampOutline', floor, [('line', (-12, -6), (12, -6)), ('arc', (12, -6), (18, 0), (12, 6)), ('line', (12, 6), (-12, 6)), ('arc', (-12, 6), (-18, 0), (-12, -6))])\nmodel.extrude('LampPocket', lamp, operation='cut', until='through_all', draft=(25, 'outward'), scope=[box])",
        "extrude_to_face": "dome = model.revolve('Dome', [(20, 30), (28, 30), (40, 0)])\npeg = model.outline('PegOutline', 'Top', [('circle', (10, 0), 3)])\nmodel.extrude('Peg', peg, until=('up_to_body', dome))\nabove = model.plane('Above', origin=(0, 50, 0), normal=(0, 1, 0))\nring = model.outline('RecessOutline', above, [('circle', (-12, 0), 4)])\ntop = model.face(dome, origin=(-12, 50, 0), direction=(0, -1, 0))\nmodel.extrude('Recess', ring, operation='cut', direction=(0, -1, 0), until=('offset_from_face', top, -1.1), scope=[dome])",
        "regions": "box = model.rounded_prism('Box', 40, 30, 20, 0, center=(0, 10, 0), axis='Y')\nabove = model.plane('Above', origin=(0, 40, 0), normal=(0, 1, 0))\nlamp = model.outline('LampOutline', above, [('line', (-12, -6), (12, -6)), ('arc', (12, -6), (18, 0), (12, 6)), ('line', (12, 6), (-12, 6)), ('arc', (-12, 6), (-18, 0), (-12, -6))])\nlens = model.split_region('Lens', box, lamp)\nmodel.appearance(box, (60, 64, 70))\nmodel.appearance(lens, (230, 200, 120))",
        "recipes": "body = model.revolve('Body', [(0, 20), (40, 20)], axis='Z')\ntop = model.plane('Top20', origin=(0, 20, 0), normal=(0, 1, 0))\nlamp = model.outline('LampOutline', top, [('line', (-6, -14), (6, -14)), ('arc', (6, -14), (9, -10), (6, -6)), ('line', (6, -6), (-6, -6)), ('arc', (-6, -6), (-9, -10), (-6, -14))])\nniche = model.recess('Lamp', body, lamp, depth=3, draft=20)\nside = model.plane('Side', origin=(21, 0, 0), normal=(1, 0, 0))\nrest, glass = model.inlay('Glass', niche, model.outline('GlassOutline', side, [('circle', (-20, 0), 5)]))\nabove = model.plane('Above', origin=(0, 23, 0), normal=(0, 1, 0))\nmodel.raised_strip('Trim', rest, model.outline('TrimOutline', above, [('line', (-12, -31), (12, -31)), ('line', (12, -31), (12, -29)), ('line', (12, -29), (-12, -29)), ('line', (-12, -29), (-12, -31))]), 0.5)\nend = model.plane('End', origin=(0, 17, 37), normal=(0, 1, 1))\nbevel = model.facet('Bevel', rest, model.outline('BevelOutline', end, [('line', (-25, -8), (25, -8)), ('line', (25, -8), (25, 8)), ('line', (25, 8), (-25, 8)), ('line', (-25, 8), (-25, -8))]))\nmodel.groove('Seam', bevel, [(20 * sin(radians(a)), 20 * cos(radians(a)), 20) for a in range(-60, 61, 20)])",
        "surfaces": "c1 = model.curve('C1', [(0, 6, 0), (0, 0, 4), (0, -6, 0), (0, 0, -4)], closed=True)\nc2 = model.curve('C2', [(15, 8, 0), (15, 0, 5), (15, -8, 0), (15, 0, -5)], closed=True)\nc3 = model.curve('C3', [(30, 6, 0), (30, 0, 4), (30, -6, 0), (30, 0, -4)], closed=True)\nskin = model.boundary_surface('Skin', [c1, c2, c3])\ncap_a = model.planar_surface('CapA', skin, at=(0, 0, 0))\ncap_b = model.planar_surface('CapB', skin, at=(30, 0, 0))\npod = model.knit('Pod', [skin, cap_a, cap_b])\ndeck = model.plane('Deck', origin=(0, 3, 0), normal=(0, 1, 0))\nsquare = model.outline('DeckOutline', deck, [('line', (-5, -10), (35, -10)), ('line', (35, -10), (35, 10)), ('line', (35, 10), (-5, 10)), ('line', (-5, 10), (-5, -10))])\nblade = model.planar_surface('Blade', square)\nmodel.cut_with_surface('Hull', pod, blade, keep=(15, 0, 0))",
        "sweep": "path = model.curve('RailPath', [(0, 0, 0), (60, 0, 0), (60, 0, 40)], bend_radius=12)\nstart = model.plane('RailStart', curve=path)\nsection = model.outline('RailSection', start, [('line', (-3, -2), (3, -2)), ('line', (3, -2), (3, 2)), ('line', (3, 2), (-3, 2)), ('line', (-3, 2), (-3, -2))])\nmodel.sweep('Rail', path, section)",
        "revolve_outline": "knob = model.outline('KnobSection', 'Front', [('line', (0, 0), (8, 0)), ('arc', (8, 0), (10, 4), (6, 8)), ('line', (6, 8), (0, 8)), ('line', (0, 8), (0, 0))])\nmodel.revolve('Knob', knob, axis='Y')\nmodel.torus('Seal', 14, 1.5, center=(50, 0, 0))\nmodel.torus('Hook', 8, 1.5, center=(90, 0, 0), axis='Z', angle=180)",
        "loft_outlines": "low = model.plane('Low', origin=(0, 0, 0), normal=(0, 1, 0))\nhigh = model.plane('High', origin=(0, 30, 0), normal=(0, 1, 0))\ninlet = model.outline('Inlet', low, [('circle', (0, 0), 10)])\noutlet = model.outline('Outlet', high, [('line', (-8, -8), (8, -8)), ('line', (8, -8), (8, 8)), ('line', (8, 8), (-8, 8)), ('line', (-8, 8), (-8, -8))])\nmodel.loft('Duct', [inlet, outlet])",
        "pattern_along": "line = model.curve('PegLine', [(0, 0, 0), (30, 0, 10), (60, 0, 0)])\npeg = model.tube('Peg', [(0, 0, 0), (0, 6, 0)], 2)\nmodel.pattern('Pegs', [peg], count=6, along=line)",
        "channel": "lid = model.rounded_prism('Lid', 80, 50, 6, 4, axis='Y')\nmodel.channel('WireLid', lid, [(-30, 3, -15), (20, 3, -15), (20, 3, 18)], 3, 2.5)",
        "on_surface": "hull = model.sectioned_solid('Hull', [(0, 20, 12), (30, 26, 16), (60, 18, 10)])\np = model.on_surface(hull, near=(8, 30, 20))\nmodel.plane('Pad', origin=p.origin, normal=p.normal, x_dir=p.x_dir)\nmodel.surface_holes('Vented', hull, [(26, 30, 0), (-26, 30, 0)], 5, 6)",
        "pipe": "model.pipe('Handle', [(0, 0, 0), (0, 40, 0), (60, 40, 0), (60, 0, 0)], 4, 12)\nmodel.helix('Spring', 8, 4, 5, 1, center=(100, 0, 0))",
        "thread": "rod = model.tube('Rod', [(0, 0, 0), (0, 30, 0)], 6)\nmodel.thread('Bolt', rod, radius=6, pitch=3, length=24, depth=1.2, center=(0, 3, 0), profile='v60', lead_in=1)\nblock = model.rounded_prism('Block', 24, 24, 12, 2, center=(40, 6, 0), axis='Y')\nhole = model.tube('Hole', [(40, -1, 0), (40, 13, 0)], 6)\nblank = model.combine('Blank', [block, hole], operation='difference')\nmodel.thread('Nut', blank, radius=6, pitch=3, length=12, depth=1.2, center=(40, 0, 0), internal=True, profile='v60', play=0.25)"
    },
    "unsupported": ["parameter_driven_face_anchor_direction", "native_tangent_anchor_frame", "face_anchor_as_numeric_point_or_arbitrary_placement", "exact_parameter_driven_ellipsoid_aspect", "parameter_removal_or_unit_change", "automatic_external_feature_rebase"],
    "example": (
        "H = model.parameter('H', 100)\n"
        "body = model.sectioned_solid('Housing', [(0, .18*H, .14*H), (.5*H, .24*H, .17*H)])\n"
        "pipe = model.tube('Pipe', [(0,.5*H,0), (0,.7*H,0), (.2*H,.85*H,.1*H)], .04*H)\n"
        "model.dome('Cap', radius=.24*H, height=.12*H, center=(0,.5*H,0))\n"),
}


API['freeform'] = (
    'Planes, outlines, curves and extrudes (6.38): model.plane, model.outline, model.curve and model.surface_curve '
    'are helpers: no body, never listed in draft.bodies, hidden in the part; a plane is never consumed, an outline '
    'is consumed by the one extrude that uses it. Inputs are checked by kind: a solid where a plane or outline is '
    'expected (or the other way round) answers INVALID_COMPONENT_TYPE. They are built from the resolved numbers of '
    'the program without native equations: an edit that changes those numbers rebuilds them (and what depends on '
    'them); a native global-variable change alone does not move them. model.face(host, origin=, direction=) is a '
    'face reference, not a component: the ray is cast again at every build, so the end follows the host. '
    "model.extrude(name, outline, operation='new'|'cut'|'join', ...) runs along the normal of the outline plane; "
    'direction picks the side (INVALID_DIRECTION when it lies in the plane). cut and join act only on scope '
    '(feature scope, no automatic body selection): join merges with scope[0] alone, a touching neighbour stays a '
    'body of its own (EXTRUDE_JOIN_DISCONNECTED when the boss does not touch scope[0]); the scope is consumed and the '
    'result body takes the extrude name. Natively FeatureExtrusion3 / FeatureCut4 with the direction flag from the '
    'sketch normal; then the change must lie on the asked side and end where planned along a ray from inside the '
    'profile (depth, the end body or face, offset +-0.02 mm); one other variant (direction, or the offset side) is '
    'tried, else EXTRUDE_DIRECTION_UNRESOLVED with both attempts (components[name].extrude.attempts). '
    'FACE_BEHIND_PROFILE: the face of up_to_face/offset_from_face is not ahead of the outline. '
    'Measured on SW2026: a boss up_to_next ends at the first body ahead that covers the whole outline, following '
    'its faces (a stepped body: each part of the outline at its own step); when no single body covers the whole '
    'outline SolidWorks makes nothing. A cut up_to_next goes through the first body ahead that covers the whole '
    'outline and cuts the bodies in scope on the way; it makes nothing when that body is out of scope. A boss '
    'up_to_body is refused when the body covers only part of the outline; up_to_face extends its face past the '
    'edges. Analyze warns EXTRUDE_END_UNCOVERED before such a build. Every body that exists before an up_to_next '
    'extrude in the program is one of its inputs: a rebuilt one rebuilds the extrude, and a rebuilt up_to_next '
    'extrude rebuilds everything after it (the tree keeps the program order). '
    "offset_from_face: ('offset_from_face', face, distance, translate=True) stops distance mm before the face, a "
    'negative distance runs past it: -1.1 is a recess 1.1 mm deep under a curved face, its floor the face moved '
    'along the extrude (translate=False: a true offset surface). Draft: blind, mid_plane and through_all are exact '
    '(a drafted extrude is a ruled frustum of the outline moved by h*tan(angle)); up_to_next, up_to_body, '
    'up_to_face and offset_from_face are estimated from rays against the draft solids and listed in estimated. '
    'Examples: examples.extrude, examples.extrude_to_face. Curves are also the inputs of surfaces: topic surfaces. '
    'Recess, inlay, raised strip, facet and groove in one line each: topic recipes.')


API['surfaces'] = (
    'Surfaces (6.39): a sheet is a surface body, not a solid. model.boundary_surface and model.loft_surface run a '
    'skin through curves (model.curve, model.surface_curve, one-loop outlines), which stay unconsumed: neighbouring '
    'patches share the curve between them and knit joins them there. model.planar_surface fills an outline '
    '(consumed) or caps the open edge loop of a sheet nearest to at; model.offset_surface copies a sheet along its '
    'normals; model.mirror mirrors sheets as it mirrors solids (not both in one call). A sheet is listed in '
    'draft.sheets, never in draft.bodies, and in get_model_context surface_bodies; inspection and export '
    'take solids. Sheets left at the end of a create or edit are hidden once the part has a solid body, as planes '
    'and curves are (measured: while a surface body is visible SolidWorks writes every body of a STEP as one surface '
    'model; export_model refuses that, VISIBLE_SURFACE_BODIES); a later build shows the sheets it uses. A boss '
    'up_to_next passes through sheets to the next solid (measured). Solids come from model.knit (sheets '
    'that close up, consumed; solid=False knits one sheet), model.thicken (consumes the sheet) and '
    'model.cut_with_surface (consumes the target; the last cut that uses a sheet takes it out of the part). combine, pattern and place take solids. '
    'Measured on SW2026 SP2.1: a boundary and a loft surface through the same three closed curves are the same '
    'surface to 0.0001 mm, and between the curves the skin follows a natural cubic through matching points of the '
    'curves (7.3733 mm where the cubic gives 7.375); dir2 curves that miss the ends of the dir1 curves make no '
    'surface (BOUNDARY_ENDS_OFF_CURVE before the build); tangency settings at the curves changed nothing and are not '
    'offered; a knit forms a solid only when the sheets close up (KNIT_NOT_CLOSED names the open edges); thicken '
    'and offset grow along the face normal or against it, a surface cut keeps the side the normal of the sheet points '
    'to. The compiler picks each side from the given point (toward, keep), checks it with a ray after the build and '
    'tries the other side once (SURFACE_SIDE_UNRESOLVED when the point lies on the sheet, SURFACE_NATIVE_FAILED with '
    'both attempts). Neighbouring curves run the same way (SURFACE_CURVE_REVERSED). dir1 alone gives the cleanest '
    'skin: dir2 curves across more than two dir1 curves ripple the surface between them (car body: '
    'BOUNDARY_DIR2_RIPPLE_RISK); split such a skin into patches of two dir1 curves. KNIT_T_JUNCTION: a corner of one '
    'sheet lies inside an open edge of another, where the knit tears; give each patch side its own curve. '
    'PLANAR_SURFACE_NOT_PLANAR: the loop a cap closes is not planar. Draft: a skin is a mesh through the curves '
    '(natural cubic across them, side edges pulled onto dir2 curves through the ends; a dir2 curve crossing in '
    'between is followed natively only and makes the skin estimated); a knit that closes is an exact draft solid, '
    'thicken is an estimate, and so is cut_with_surface where the sheet ends inside the body. An edit of one curve rebuilds the surfaces through it and what '
    'depends on them. Example: examples.surfaces (a pod knitted from a skin and two caps, cut by a flat sheet). '
    'model.trim_sheet cuts a sheet along an outline: topic regions.')


API['regions'] = (
    'Zones and trimmed sheets (6.40). model.split_region(name, host, outline, direction=) projects an outline onto '
    'the faces of a one-body solid and splits them there (natively InsertSplitLineProject: the outline sketch and '
    'the faces its rays meet); model.appearance(region, rgb) colours the zone after every build. The zone is found '
    'from the geometry each time: a face belongs to it when an interior point of it lies inside the outline seen '
    'along direction and is the first point of the body met there, so the colour stays when an edit rebuilds the '
    'faces or a Boolean takes the host (the zone then lies on the result). The host keeps its body, name and '
    'colour rules (the split pieces still count as its faces) and stays usable; the outline is consumed. direction '
    'runs from the outline to the faces; without it the side of the outline plane where rays meet the host '
    '(SPLIT_DIRECTION_AMBIGUOUS when the host lies on both sides). Measured on SW2026 SP2.1: SolidWorks splits '
    'every selected face wherever the outline projects onto it, also the far side of a closed face (a rectangle '
    'in front of a cylinder split its front and its back), so a zone on a cylinder leaves a split line on the back '
    'too, in the colour of the body; an outline beside the faces makes no split line (SPLIT_OUTSIDE_FACES, also '
    'predicted by analyze); a split line names the body after itself unless it has a name of its own: the compiler '
    'gives the host its name back. Split a body after its fillets and chamfers (edges=\'all\' would take the split '
    "edges too). model.trim_sheet(name, sheet, outline, keep=, direction=) splits a sheet the same way and deletes "
    'the pieces on the other side of keep (Delete Face): the inside of the outline is what the outline sees, keep '
    'outside cuts a window, keep inside keeps the disc (measured: a 40 x 30 sheet without a circle of radius 6 '
    'kept 1086.9027 mm2, 1200 - 36 pi). The draft cuts the drafted sheet exactly along the outline. '
    'TRIM_REMOVES_ALL and TRIM_REMOVES_NOTHING name a keep on the wrong side or an outline that trims nothing. '
    'Example: examples.regions.')


API['recipes'] = (
    'Recipes (6.41): one line each for details the car body needed by hand. model.recess, model.inlay, '
    'model.raised_strip and model.facet expand into planes, outlines and extrudes (topic freeform) named after the '
    'recipe: <name> is the result; <name>_Floor, <name>_FloorOutline, <name>_Pocket, <name>_Blank, '
    '<name>_BlankOutline and <name>_TopOutline are internal nodes, listed with the components and counted in the '
    '1024, and an edit rebuilds only what changed (a deeper recess: its floor plane, floor outline and cut). '
    'direction runs from the outline into the host; without it the opposite of the outline plane normal, so let '
    'the plane face out of the host as a face normal does. Put the plane of a recess on the surface (depth is '
    'measured from the plane), the plane of an inlay with proud= and of a raised_strip farther out than they stand '
    'proud. model.face(host, direction=) without origin starts its ray inside the profile of the extrude, so the '
    'faces of the recipes follow their outlines. model.groove is a node of its own: every piece of the line is '
    'projected onto the host as it is before the first cut, then each piece is a sweep cut with a circular profile '
    '(measured on SW2026 SP2.1: CreateDefinition(swFmSweepCut), CircularProfile, the body selected with mark 8 as '
    'feature scope; 0.15 mm deep at every point of a 0.3 mm groove on a cylinder and on a box, 0.06-0.11 s per '
    'piece; ISweepFeatureData.FeatureScopeBodies made no feature); a piece SolidWorks refuses is tried once along '
    'the reversed path, then GROOVE_NATIVE_FAILED names the piece. Features <name>_Cut<k>, sketches '
    '<name>_Path<k>. Draft: recess, inlay, raised_strip and facet as their extrudes (exact through all, estimated '
    'at face ends); a groove keeps its host (estimated). Warnings: RECIPE_FLOOR_OUTSIDE (the flat floor of a '
    'recess lies outside the host: a plane normal into the host would make it a through cut), RECIPE_NO_EFFECT (a '
    'recess, facet or inlay that removes nothing: the outline beside the host or on its wrong side), '
    'RECIPE_REMOVES_MOST (a facet taking more than half of its host). Example: examples.recipes.')


API['probe_model'] = (
    'probe_model(mode, document_path, ...) measures the built part read-only (6.42); source="draft" probes the '
    'drafted program of document_path (or code) instead, COM-free and in seconds. A frame {origin, u, v, w} is '
    'yours: v is made orthogonal to u, w defaults to u x v, rays start on the plane origin + a*u + b*v and run '
    'along w, so keep the plane in front of the surfaces (u = X, v = Z gives w = -Y: looking down). box [a0, a1, '
    'b0, b1] and step_mm make the grid (default the longer side / 200, at most 250000 nodes, one native ray each, '
    'about 2500 rays/s). Depth is the distance along w; heights count back toward the plane, so a recess is lower. '
    'mode=rays: rays=[{origin, direction}] (up to 1000), hits first|all: point, distance, normal, body and the '
    'component whose feature made the face (a ray running in the plane of a face also reports its edges: normal '
    '[0, 0, 0], no component). mode=height_map: depth statistics, the base plane of the larger half of the nodes, '
    'features RECESS/BUMP (threshold_mm from that plane: area, extent along u and v, centre in mm, depth range, '
    'max_mm), values at points [[a, b]], npz_path (a, b, depth, body, bodies, normal, origin, u, v, w, step; '
    'arrays [j, i]) and an image. The plane base follows a face curved within the box (a cylinder r 20 under a '
    '27 mm box: a BUMP on the crest, RECESS on the flanks, its 3 mm niche read 0.6 mm deep); base="quadratic" '
    'fits a quadratic instead (base_surface: formula, radii at the box centre, positive for a crest): the same '
    'niche 3.01 mm deep, radius 18.1 across, flat along, and two 0.29 mm slivers at_box_edge, where a circle '
    'leaves a parabola. at_box_edge: a region that may go on beyond the box. mode=sections: plane {axis, '
    'offset_mm} | {origin, normal}: per body the polylines of the '
    'tessellated bodies (closed, role outer | hole, length_mm, area_mm2, bounds_uv, uv points simplified to 0.005 '
    'mm; every point in details_path). mode=diff_reference: the same grid on the model and on reference_mesh '
    '(transform as in compare_mesh; the mesh is clipped at the frame plane): difference_mm = model height - '
    'reference height along w (positive: the model stands out of the reference; mean, mean_abs, rms, p95_abs, '
    'max_abs with its place) and normal_mm, the same difference times the cosine between w and the model face '
    '(native normals, facets of the draft): the distance of the two surfaces along the normal, which tolerance_mm '
    '(default 0.1) and the regions MODEL_ABOVE / MODEL_BELOW use (max_mm along w, max_normal_mm along the normal); '
    'MODEL_ONLY / REFERENCE_ONLY are outlines that differ. On a face steep to w (a wall or silhouette seen at a '
    'grazing angle, steep_nodes beyond 75 degrees) a small sideways offset reads long along w: the draft of a '
    'smooth loft against the STL of the built one differed by 0.25 mm along w at its silhouette and by 0.021 mm '
    'along the normal. npz and a difference image (normal distance). bodies limits the bodies (default every '
    'visible solid). Files go to directory (default beside the part).')


API['progress'] = (
    'RUNNING answers, wait_operation and get_executor_status expose progress for the current phase: '
    'completed, total (null if unknown), unit, updated_at, last_advance_at, rate_per_sec, '
    'seconds_without_progress and phase_percent. Phase percentage is not overall export percentage. '
    'A heartbeat does not advance a counter. NO_PROGRESS_OBSERVED never cancels or retries COM. '
    'In an idle status reader.progress.finished is true: the last operation finished, its age is not a stall. '
    'Expert get_session_metrics remains COM-free while CAD is busy. Executor reader diagnostics '
    'show the current and last tessellation COM method, index, elapsed time and HRESULT. '
    'Per-method timings and cache hits are retained in delivery manifest tessellation records.')
API['operation_history'] = (
    'wait_operation reads completed results after reconnect without CAD execution; '
    'result_history.from_journal marks historical evidence, not validation of current files. '
    'Status COMPLETED is separate from success and error_name. Results expire after seven days, '
    '128 ordinary completed results or 128 MiB. Each JSON payload and its image set is limited '
    'to 16 MiB. Unresolved operations and request receipts are never automatically evicted. '
    'Missing/changed assets, expired/corrupt results and unknown IDs have distinct diagnostics. '
    'An owner lost before completion still requires OUTCOME_UNKNOWN recovery.')
API['execution'] += (' Expert get_session_metrics is also COM-free; read progress and operation_history for details. '
                     'While an operation runs, get_model_context answers from its last live answer (data.cache: '
                     'from_cache, age_sec, busy_operation, revision_may_change) instead of waiting.')
API['revision'] = (
    'The revision of a part is what it is, not how it is shown: program revision, parameters, feature count, '
    'configuration and a fingerprint of every solid body (faces, exact extents, volume, area, centre of mass). '
    'Turning the view, changing the display or a rebuild that regenerates the same solids keep it; a feature '
    'changed by hand, saved or not, changes it. An edit or revert with the current revision on a part that has '
    'only unsaved display changes (program, parameters, features and solids unchanged, feature inventory '
    'INVENTORY_MATCH) saves the part first and says so in auto_saved. STALE_REVISION of an edit or revert carries '
    'current_revision and document_dirty; that of observe_model, inspect_model, probe_model, compare_mesh, '
    'section_reference and export_model carries document_dirty only: get_model_context(document_path=...) gives '
    'the revision. DOCUMENT_DIRTY names the reason (FEATURE_INVENTORY_CHANGED, NO_PROGRAM_RECORD) and '
    'recommends expert_tools save_document, then get_model_context.')
API['errors'] = (
    'Every error names its domain code at the top level (Error Code: SECTION_ORDER, error_name). Errors of the '
    'program carry fix="code", recoverable=true and the place: component, kind, line (call_line for a helper '
    'the program defines), source_line, and what is wrong: station/index/value/previous for SECTION_ORDER, '
    'segments and the crossing point (model coordinates) for a crossed outline. Python errors in the program '
    'answer PROGRAM_EXCEPTION or PROGRAM_SYNTAX with the line. Errors of the document state carry fix="state". '
    'recommended_actions say what to change.')
API['mesh_reference'] = (
    'compare_mesh(document_path, reference_mesh, transform=None, align="none"|"translation", tolerance_mm=0.3, '
    'bodies=None, exclude=[[[x,y,z],[x,y,z]] | {bbox, label}], views=["front","right","top"], directory=None, '
    'sample_spacing_mm=auto, max_clusters=20) compares the built bodies with a reference STL/OBJ/PLY in 3D: '
    'model_to_reference and reference_to_model {mean_mm, p95_mm, max_mm}, within_tolerance_share and clusters '
    '[{number, kind: MODEL_OUTSIDE_REFERENCE (extra material) | REFERENCE_NOT_COVERED (a missing detail), center_mm, '
    'bbox_mm, area_mm2, max_depth_mm, body, surface_components, nearby_components}] plus heat maps (red outside, '
    'blue inside, numbered clusters). transform places the mesh in model coordinates: {translate, rotate_deg, '
    'scale} or {matrix}; a Z-up mesh with its front toward -Y needs rotate_deg [-90, 0, 0]. align="translation" '
    'fits the remaining shift and reports it (fitted_alignment). exclude leaves out zones the model omits on '
    'purpose. section_reference(document_path, reference_mesh, plane={axis, offset_mm} | {origin, normal}, '
    'zone=[[x,y,z],[x,y,z]]) cuts both with one plane: distances of each section from the other and an overlay; '
    'zone keeps both sections inside that box and frames the overlay on it. compare_reference accepts a '
    'reference mesh as image_path and renders its silhouette itself, in model coordinates.')

API['workflow'] += (
    ' Arguments: the server refuses an argument a tool does not declare (INVALID_ARGUMENT with did_you_mean) and '
    'treats a declared default as not given. Some MCP clients (clientInfo local-agent-mode-*, the bridge of a '
    'desktop app) drop an undeclared top-level argument before the call, so a misspelt name is ignored without '
    'an error, and send every declared default; nested objects reach the server and are checked. '
    'get_executor_status client.transport.arguments says what the current client does: spell names as the schema '
    'does. Views: 256 px thumbnails beside the files by default; return_images="inline" for full size, "paths" for '
    'none; every frame of observe_model has a mapping from model mm to its pixels.')

API['pitfalls'] += (
    ' (17) A platform connecting separate supports is a useful first union input. A failed union '
    'can retry once after proving unchanged feature/body state and a connected temporary union. '
    'Read input_order, resolved_order and connectivity diagnostics. Bounding-box overlap or point '
    'contact alone does not prove one valid solid. Difference inputs are never reordered.')

API['warnings'] = (
    'Every warning has a stable warning_id (code, component, target, plane or side): the same harmless warning '
    'keeps its id from one analyze to the next. accept_warnings=[ids or {code, component, min_gap_mm}] in the '
    "call, or model.accept_warning('NEAR_COINCIDENT_CUT', component='SillGroove', min_gap_mm=0.1) in the "
    'program, moves known harmless ones to accepted_warnings. new=true marks a warning the previous revision of '
    'the part did not have; new ones come first, then the thinnest. Predictions before a build: '
    'COPLANAR_UNION_CONTACT (inputs of a union or intersection that overlap and also touch in one plane: the '
    'native body comes out invalid; separate the faces by 0.01 mm or let them cross), LOFT_STEEP_SECTIONS '
    '(a smooth loft whose radii change faster than 10 mm per mm between stations: SolidWorks rejects it; '
    "stations name the span, spans='auto' splits it there), SURFACE_PATCH_CURVATURE (a patch zone curved "
    'tighter than twice the thickness or across a face edge), TUBE_BEND_TOO_TIGHT, SURFACE_PATCH_WIDE_MASK, '
    'NEAR_COINCIDENT_CUT, EXTRUDE_END_UNCOVERED (an extrude SolidWorks makes nothing of: a boss up to a body '
    'that covers only part of the outline, a boss up to next with no single body ahead covering the whole '
    'outline, a cut up to next whose first body covering the outline is out of scope; target_component, '
    'first_bodies, rays_missing; see topic freeform), BOUNDARY_DIR2_RIPPLE_RISK (dir2 curves across more than two '
    'dir1 curves), KNIT_T_JUNCTION (a corner of one knitted sheet inside an open edge of another: sheets, at) and '
    'PLANAR_SURFACE_NOT_PLANAR (a cap on a loop that is not planar: deviation_mm; see topic surfaces), '
    'SPLIT_OUTSIDE_FACES and SPLIT_DIRECTION_AMBIGUOUS (a split region or trim whose outline meets no face, or '
    'meets the body on both sides of its plane), TRIM_REMOVES_ALL, TRIM_REMOVES_NOTHING (topic regions), '
    'RECIPE_FLOOR_OUTSIDE, RECIPE_NO_EFFECT and RECIPE_REMOVES_MOST (a recipe on the wrong side of its host or '
    'without effect; topic recipes), PLANE_CUT_PARTIAL (a half_space or plane_cut with a size whose square around '
    'the point does not reach the whole body: remaining_mm3 stays on the cut side; needed_size_mm, or leave size '
    'out). '
    '6.46.0rc68: CUT_REMOVES_NOTHING (a cutter that only touches, or takes a layer under 0.02 mm), CUT_SPLITS_BODY and '
    'CUT_LEAVES_FEWER_BODIES (another number of bodies than expected_bodies; certainty likely: read off an estimated draft, '
    'the pieces over 1 mm apart), CUT_REMOVES_ALL and INTERSECTION_EMPTY (a Boolean that leaves no body), '
    'UNION_INPUTS_TOUCH, '
    'UNION_DISCONNECTED_PREDICTED (pieces, gap_mm, certainty), CUTTERS_TOUCH_ALONG_EDGE and CUTTERS_NEARLY_TOUCH (two cutters '
    'that meet along an edge leave a mesh that is not closed), EDGES_NOT_FOUND (a fillet or chamfer that selects nothing), FILLET_EXCEEDS_GEOMETRY and CHAMFER_EDGE_TOO_FLAT (topic edges), '
    'FACE_MISS and FACE_BEHIND_PROFILE (an extrude up to a face its profile does not meet), DRAFT_ANGLE_CLOSES_EDGES, '
    'EXTRUDE_DIRECTION_SIDE_ONLY, SURFACE_CURVES_CROSS, SECTION_SIDE_VANISHES and SECTION_STARTS_APART (sections of a skin '
    'that do not correspond: match), WALL_TOO_THIN, MANY_STATIONS (over 24 sections: time), '
    'RECORD_NEARLY_FULL (topic history), DRAFT_ESTIMATED (what is measured on an estimate). '
    'After a build: EXTRUDE_END_BY_VOLUME and SURFACE_OFF_DRAFT (built, but not quite as drafted), BOOLEAN_CRUMB_DELETED (a cut '
    'almost along a face left a body of no thickness; the feature <name>_Crumbs deletes it; built_again names the cuts an '
    'edit built anew for that), MESH_NOT_MANIFOLD '
    '(mesh_check looks at the mesh of every changed body; validation=fast skips it), FACE_COUNT_JUMP and FILE_SIZE_JUMP (a '
    'body with twice the faces, a file with twice the MB: faces and file_mb of the answer), SYSTEM_MEMORY_LOW (who holds the '
    'memory). What the finished part disproves is left out of its answer. Also after a build: '
    'NATIVE_BODY_INVALID (every kernel fault with its code, entity, point, '
    'owning and neighbouring components and the plane they meet in), NATIVE_EXTENT_DISAGREES (GetExtremePoint '
    'missed an extreme; the answer already carries the corrected extents), NATIVE_EXTENT_ASYMMETRIC, '
    'DRAFT_NATIVE_EXTENT_MISMATCH, SOLIDWORKS_MEMORY_HIGH.')
API['preview'] = (
    "execute_model_code(mode='preview', components=[names], code=... | code_path=... | document_path=...[, patch]) "
    'builds the components and everything they are built from in a new unsaved part, checks every body with the '
    'kernel (faults with places), measures exact extents and the time per component (timings_ms.components), '
    'closes the part without saving and activates the previous document again: one loft, rim or fillet in '
    'seconds instead of a full build. The answer has two pictures, the faces of every body (bodies[].faces) and '
    'face_count: a mesh of ribs shows here whether it has 600 faces or 1500. status PREVIEW_BUILT, PREVIEW_INVALID_BODY or PREVIEW_FAILED (error names '
    'the component, for a loft the failing stations).')
API['source_files'] = (
    'execute_model_code(code_path=...) reads the program from a UTF-8 file instead of code; every answer carries '
    'source_sha256, the SHA-256 of the exact text (UTF-8, LF line ends), beside program_hash (the hash of the '
    'compiled graph, independent of formatting). get_model_context(source_path=...) writes the embedded program to '
    'a file and answers only its path and source_sha256; analyze with document_path and code or code_path returns '
    'source_diff (changed lines) and changed_components.')
API['progress'] += (
    ' Builds publish completed/total counters per component (native_create, native_update, preview_build). '
    'NO_PROGRESS_OBSERVED needs both the counter and the CPU time of SolidWorks to stand still for 60 s '
    '(seconds_without_cpu); eta_sec comes from the durations of the last builds of the same part.')
API['mesh_reference'] += (
    ' exclude and include also take {cylinder: {axis, center, radius, from, to}}, {sphere: {center, radius}}, '
    '{component: name} (its drafted box) and {body: name}; samples.zones counts what each zone removed. '
    'visible_only=true compares only samples seen from outside along one of 14 directions (inner faces of split '
    'parts leave the statistics); ignore_interfaces=true leaves out model samples inside or within tolerance of '
    'another model body. max_location names the largest deviation of each direction (point, body, '
    'surface_components, nearby_components) even when its cluster is too small to be listed.')
API['mesh_reference'] += (
    ' Beyond distances compare_mesh reports findings, each with center_mm, area or length, body and components: '
    'ORIENTATION (a face turned against the reference: mean angle, turn axis; fix the angle of that face), '
    'DETAIL_MISMATCH (the angle varies over one model face: steps, ribs, grooves or another curvature are '
    'missing), SUBTOL_SYSTEMATIC (a face uniformly 0.3-1 tolerance off to one side: move it), CREASE_SHIFT / '
    'CREASE_MISSING / CREASE_EXTRA (edges found on sections along X, Y and Z, with profile rows: station, '
    'reference, model). accept=[{zone, max_mm, reason}] keeps intended differences (joints, simplifications) out '
    'of max, clusters and findings and checks them against max_mm; baseline="last" (or a details_path) says '
    'which regions improved or got worse; sections={axis, from, to, step, zone} adds a station table; the full '
    'record is in details_path. Lengths follow detail_scale_mm, the size of the compared region (1 mm for '
    '40-160 mm regions, proportional otherwise), and normals are interpolated over the facets of smooth '
    'surfaces, so small parts, large ones and coarse low-poly references are read alike; include=[zone] zooms '
    'in for finer detail. probe_reference(reference_mesh, mode, transform, zone) measures the reference before '
    'and while modelling, COM-free: render (any view or camera, zone close-up, document_path draws the model '
    'beside it), sections ({axis, from, to, step}: creases with turn, straight runs with slope, crossings at '
    'sections.at), height_map (zone + direction: heights, slopes, base plane or base="quadratic" over a curved '
    'face, RECESS/BUMP with extent and depth, values at points), feature_lines, fit (plane, sphere, cylinder, cone, '
    'torus: parameters, rms, best), '
    'components and symmetry. Measure a detail there before modelling it instead of guessing from images.')
API['mesh_reference'] += (
    ' probe_model(mode="diff_reference") compares height maps of the built part (or its draft) and the reference '
    'in a frame of your own: a niche or a lip that the distances average away shows as a region (topic '
    'probe_model).')
API['mesh_reference'] += (
    ' Hidden bodies (6.44): compare_mesh, section_reference, probe_model, probe_reference(document_path) and '
    "compare_reference(source='native') take the visible solid bodies, as the native views and rays do; a body "
    'named in bodies counts even when hidden, and hidden_bodies_left_out names the hidden ones an answer left out. '
    'A zone {body: name} may name a hidden body (its box from its own tessellation).')
API['folders'] = (
    'Folders of the feature tree (6.46.0rc66). model.folder(\'Body\') puts the components made after it into the '
    'folder Body until the next model.folder; \'Wheels/Front\' is a subfolder of Wheels; model.folder(None) ends it; '
    'model.folder(\'Lamps\', [lamp_l, \'LampR\']) puts listed components into a folder wherever they are made, and '
    'a list wins over a section. A plane or outline no folder names follows the components that use it when they '
    'share one folder. create makes a folder around the features of each folder\'s components; analyze lists the '
    'folders (name, parent, components, first, last). The tree follows the program order: components of one folder '
    'that do not follow one another make several folders Name, Name (2) (FOLDER_SPLIT names the folder and the line), '
    'so keep each area of the program together. Edits keep the tree as a fresh create makes it: a topological edit '
    'builds every new or rebuilt component right after the component before it in the program, inside its folder '
    '(placement: in_place, with its rollbacks and the time the rebuild of the following features took), a '
    'component moved in the program order is built again at its new place (moved_components), and folders follow '
    'the program after every create and edit without moving a feature: a program folder that does not hold exactly '
    'its components is deleted (its features stay) and made again around them (folders: kept, made, deleted). A '
    'definition edit (sizes, positions) keeps every feature and its folder. A component that is built again keeps '
    'its name, type, place, folder, body name and colour; only its internal SolidWorks id is new, which matters '
    'only for references picked by hand on its faces (a mate in an assembly, a drawing dimension). Building in place '
    'rebuilds the features after the place: on a part of 400 features a new component after the first one took 73 s '
    'instead of 65 s at the end of the tree. A part an edit of 6.46.0rc65 or earlier changed may not be in program '
    'order: its edits build at the end (placement: end_of_tree with the reason) and folders that would take foreign '
    'features in are left out (FOLDER_NOT_CONTIGUOUS): create with replace=true over the part builds it in program '
    'order with its folders. A folder made by hand no longer stops an edit (folders are left out of the '
    'EXTERNAL_FEATURE_CHANGE check). 6.46.0rc68: a component added at the end of a folder goes into it without making it '
    'again (folders: grown); FOLDER_NAME_TAKEN (a feature has that name: SolidWorks does not tell capitals from small '
    'letters), FOLDER_INCOMPLETE and FOLDER_CONTENTS_DIFFER say after the build which folder does not hold what the program '
    'says, empty_folders which ones were left empty. SOLIDWORKS_MCP_BUILD_IN_PLACE=off builds at the end of the tree as before.')
API['appearance'] = (
    'Colours are not geometry: changing them rebuilds nothing and leaves the program hash. In the program, '
    'model.appearance(target, rgb, surface_kind=None, bbox=None, transparency=None) colours the faces a component '
    'made (rgb (r, g, b) 0-255 or "#rrggbb"; surface_kind plane|cylinder|cone|sphere|torus|bspline and bbox narrow '
    'the faces); rules are re-applied after every create and edit and mirrored bodies copy the mirror-image face. '
    'On a built part expert_tools set_face_colors(rules=[{rgb, component | body | feature, surface_kind, bbox}]) '
    'and set_body_color(colors={body: rgb}) colour many faces or bodies in one call. The colour of the whole part: '
    'model.part_color(rgb) in its program, or expert_tools set_part_color(rgb, assembly=<.SLDASM> | parts=[...]) for '
    'many parts at once (faces and bodies with a colour of their own keep it). export_model(appearance=true) writes '
    'STEP AP214 with face colours and model.3mf with colours and objects named after the bodies; the system '
    'export options are restored afterwards. In execute_python, MaterialPropertyValues writes are routed through '
    'a verified VT_R8 helper (set_rgb, faces, swconst are available there).')
API['inspection'] += (
    ' printability={scale: 2, min_wall_mm: 0.8} gives the thresholds in print millimetres of a model printed '
    'twice its size; walls and support carry *_print_mm beside the model values. body_pairs items take scale too '
    '(clearance limits in print mm, clearance_print_mm in the answer).')
API['memory'] = (
    'Every create and edit answer carries memory: SolidWorks private memory, its share of the physical memory, '
    'growth since this MCP process first saw it and during the build. SOLIDWORKS_MEMORY_HIGH lists its reasons '
    '(commit headroom, absolute, share_of_physical, growth_since_start, growth_this_build). A create or edit '
    'first restarts SolidWorks when it holds more than memory.auto_restart_above_gb (SOLIDWORKS_AUTO_RESTARTED in '
    'warnings): by default half the physical memory, 4-24 GB (auto_restart_source physical_memory; 10 GB when it '
    'cannot be read); SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB in the environment of the server sets a number of GB or '
    'off. No restart under a session lease, while an assembly program builds its parts, with several documents '
    'open, or when the build after the last automatic restart already needed about as much '
    '(SOLIDWORKS_AUTO_RESTART_SKIPPED). Parts are saved after every mutation, so nothing is lost. The server process itself: '
    'expert server_memory lists its caches; the drafts together stay under SOLIDWORKS_MCP_DRAFT_CACHE_MB (512), '
    'clear_caches=true empties them, and the drafts of assembly parts are kept on disk (part-drafts, '
    'SOLIDWORKS_MCP_PART_DRAFTS_MB, 1024), so a new process need not draft them again.')
API['mechanisms'] = (
    'What moves in an assembly program (6.46.0rc68). j = asm.joint(name, moving, axis, kind="turn" | "slide" | "screw", '
    'lead=mm a turn) and asm.pose("open", {"lid": 95}) name joints and positions from the start pose of the program. Checks '
    'on the bodies, without moving the model: asm.check.motion(j, angles= | travel=); asm.check.path([poses]) the way through '
    'several joints, or asm.check.path(c, poses=[{"at", "rotate"}, ...]) a component along no single axis: the first pose is '
    'where the way starts, first_contact names the pose, the place and the pair; asm.check.insertion(c, direction, distance) '
    'a component pushed into its place (still_to_go_mm); both measure parts near each other between the steps too, every '
    '0.5 mm of their way (unseen_mm where that would have taken too long); asm.check.access(screw, diameter=6, length=80, '
    "at=screw.port('Head')) whether a screwdriver reaches the head (blocked_by, free_length_mm) and how deep the shank bites "
    '(engagement [{component, mm}]); asm.check.free_map({"yaw": (0, 90), "pitch": (0, 60)}, goal=pose, step=5) a map of the '
    'free positions of two joints ("." free, "#" blocked), what blocks them and a way to goal (START_BLOCKED, NO_FREE_WAY); '
    'asm.check.seating(near=.5, touch=.05, holes=True) what every component sits on, and which one on nothing; '
    'asm.check.passage(start, end, diameter) whether a wire goes between the components, widest_mm the one that just does, '
    'and the points of its way (nearer to the two ends than ends_not_measured_mm nothing is measured). '
    'A closed chain no joint describes is driven by one of its mates: asm.check.motion(mate="swing", values=[0, 90], step=2) '
    'lets SolidWorks solve every step and measures there: branch_jump (the chain went to its other solution), dead_points, '
    'not_solved, gears; the model is put back. Expert drive_mate shows the same in pictures and says how far every component '
    'went. A gear pair: asm.mate.gear(a, b, (teeth_a, teeth_b)). On an assembly without a program: inspect_model(checks='
    '"asm.check.insertion(\'lid-1\', direction=(0, 0, -1), distance=40)") with the names of its components; asm.joint and '
    'asm.pose may stand before the checks. analyze measures all of them on the drafts, except motion by a mate. A hose or a '
    'cable: expert route_hose between two ports (length, tightest bend, points for model.tube). A bare wire, a strip or a '
    'seal that is no component takes no part in any check: make it a part.')
API['pictures'] = (
    'observe_model on an assembly arranges the picture, never the model: hide=[components], opaque=[transparent ones], '
    'explode={component: [dx, dy, dz]} in mm, section={"axis": "X", "offset_mm": 12} (the half towards the eye '
    'goes unless remove names it), labels={component: text} ({"*": ""} names all; labels_not_visible lists what no line can '
    'reach), pose={joint: value}, highlight and color_by="body". A part takes section too. compare_with=<.SLDPRT, .SLDASM, '
    'program .py, "previous" or a label of history> puts a second model beside it with one camera and one scale; '
    'fit="content" crops both alike. drive_mate photographs a mechanism at several positions. Photographs and scans: '
    'solve_camera finds the camera from points known on the model, overlay_model draws the model over the photo, '
    'photo_to_model turns pixels into coordinates on a plane or a surface, blueprint straightens a scanned drawing and lists '
    'the lines the model has no edge for.')
API['history'] = (
    'Every edit and every create with replace=true keeps the state before it: the last three, and any number of pinned ones '
    '(expert history(document_path, pin="before RC"), COM-free). mode="revert" takes the last one back, to=<label or id> any '
    'kept one without using it up; what was there goes into the history. create with replace=true also works while open '
    'assemblies or drawings hold the part: they show the new one (held_by), and mates on it are made again '
    '(mates_made_again, mates_with_errors, mates_lost: the next edit of the assembly makes them). Other documents that use a '
    'changed part: expert rebuild_references. An edit '
    'names the assemblies it touched (affected_assemblies); an assembly that is changed only because its parts were rebuilt '
    'is saved by the server (auto_saved), anything else answers DOCUMENT_DIRTY with dirty_reason and unsaved_documents. '
    'get_model_context(detail="revision", explain=true) says what a revision is made of and what changed since the last '
    'commit. A create that fails late keeps what it built as <name>.failed.SLDPRT (failed_build in the error): look at it, '
    'correct the program and call create with resume=true, equal components stay. The program travels inside the part: '
    'record in the analyze answer says how full that is before the build (RECORD_NEARLY_FULL, RECORD_LIMIT; 1 MB, 1024 '
    'components). Parts saved by 6.46.0rc68 are not read by older servers: restart every session.')
API['printing'] = (
    'Before a build: model.print_settings(target, min_wall_mm=0.8) makes analyze name thinner walls (WALL_TOO_THIN), expert '
    'print_check(mode="thickness" | "narrow_slots" | "row" | "printability", source="draft", code_path=...) measures a draft, '
    'the same call a built part or an .stl/.3mf: thin walls with their component (wedge_deg marks an edge that runs out), '
    'gaps a slicer closes, a row of slots along a line, overhangs. export_model writes one delivery of one part or assembly; '
    'step=false leaves the STEP out, print=false the print files. A folder that is kept for the printer: expert '
    'export_print_set(directory, assembly= | items=): an STL per object on its print face, print_set.json with the part, '
    'revision and shape of every file; a repeated call writes only what changed and moves the old versions to Obsolete. '
    'identify_print(file) says which parts and which versions lie in a slicer project (current, retired, file, unknown; '
    'print_sets names what is missing). One colour for whole parts: model.part_color in the program or expert set_part_color. '
    'The project for somebody else: expert pack_and_go copies an assembly with everything it refers to.')
API['mesh_numbers'] = (
    'Exact numbers from triangles without SolidWorks: expert mesh_geometry(mode): cad_faces (planes with outlines of lines '
    'and arcs, cylinders, cones, spheres, tori), sketch (a section as closed loops; a mesh with a missing face too: open_mesh, '
    'closed_by_lines), stations (sections with equal numbers of points for model.curve and loft_surface), features (holes, '
    'pins, pockets), mate_search (at and rotate that put the pins of one mesh into the holes of another), overlap. Its '
    'segments go into model.outline as they are. compare_mesh takes several reference meshes at once (reference_meshes='
    '[{path, transform, component}]: references names what is not in the model), ignore_inside=true leaves reference faces '
    'inside the model out. It measures the model on its true curved faces, not on the facets that show them; the facets of '
    'a coarse reference stay in the distances and no longer read as an offset of the model (reference_facets says how far '
    'they stand off). bind_mesh gives a part that holds only graphics its mesh for the checks.')
API['pitfalls'] += (
    ' (18) Inputs of a union that overlap and also touch in one plane (a step face on a disc face, a disc edge '
    'in the plane of a lip) give NATIVE_BODY_INVALID: COPLANAR_UNION_CONTACT predicts it in analyze. (19) A smooth '
    "loft fails natively where its radii change faster than about 10 mm per mm: LOFT_STEEP_SECTIONS; spans='auto' "
    "splits it there. (20) Cut by an inclined plane with model.plane_cut instead of a rotated prism helper. (21) Time and memory of a "
    'polygon: a section of model.prism, loft or revolve whose straight sides follow no parameter is drawn with plain '
    'lines, about 0.01 s each. One side bound to a parameter (for a prism its depth or center too) makes every side of the '
    'sketch a native curve by formula; time and the memory SolidWorks keeps until its restart grow with the square of their '
    'number: 26 sides take 1.7 s and 0.5 GB, 40 sides 1.1 GB; above 4 GB in all SOLIDWORKS_MEMORY_FORECAST says so. Where a parameter only shifts the outline, draw it at a '
    'fixed place and move the body: model.place(name, [prisms], frame=model.frame(origin=(0, 0, shift))), one place for all '
    'that move alike; the shift stays off zero (an arm of ten such outlines: 76 s and 0.3 GB, not 150 s and 12 GB). '
    'Otherwise keep parameters out of polygons of more than about 12 sides, or take model.plane, model.outline and '
    'model.extrude (26 sides 1.1 s): that outline follows a parameter through an edit of the program, not by itself in SolidWorks.')
API['python'] = (
    "expert execute_python(code | script_path, args=None, namespace='fresh'|'session', checkpoint=false) runs "
    'Python on the server STA inside ISldWorks.CommandInProgress (a COM call of a large part about 0.3 ms, not 4; '
    'command_in_progress=false runs it outside). Raw COM is in metres, every helper in mm. '
    'Names: sw (ISldWorks), doc (active '
    'document), automation, com_get(obj, member), typed(obj, "IFace2"), cast(obj, "ISketch") (QueryInterface: None '
    'when the object has no such interface), supports(obj, interface), swconst.<enum>, VARIANT, array_r8(values), '
    'ARGS (the args object), progress(done, total, label), result (shown in the answer). '
    'Geometry: closest_point(face, xyz), extreme_point(body, direction), robust_bbox(body) (exact extents), '
    'surface_kind(face), faces(body), face_owner(face), body_by_name(name), doc_title(doc). '
    'Sketches: sketch_points_mm(sketch | segment) (points in model mm), spline_points_mm(segment), '
    'sketch_to_model(sketch, points), model_to_sketch(sketch, points), also for a sketch that is not active; '
    'as_sketch(name | feature). Features: feature_data(feature | name, access=False) is the typed I*FeatureData '
    '(access=True calls AccessSelections: the model rolls back and the part reads as changed; end with '
    'modify_definition(feature, data) -> {ok, modified, error_code} or data.ReleaseSelectionAccess()); '
    'error_code(feature) -> (code, warning); end_condition_refs(feature). select(entities, mark=0, append=False) '
    'selects features (or names), bodies, faces, edges, vertices, sketch segments and points with the right call. '
    "Bodies: combine('add'|'subtract'|'intersect', bodies, name=None, check=True, keep_name=False) -> {ok, feature, "
    'bodies_out, consumed, precheck} or {ok: false, reason: NO_OVERLAP | NOT_JOINABLE | COMBINE_FAILED | '
    'GUARD_FAILED}, checked on temporary copies first (add passes no main body: with one SW2026 joined only the '
    'tools; subtract takes the first body as the main body); with a body that has kernel faults the copies cannot '
    'judge: precheck "skipped", the native Combine runs and guard checks the result (no new kernel faults, the other '
    'bodies unchanged); COMBINE_FAILED carries kernel_errors and coincident (faces of the bodies in one plane); '
    'combine_check(op, bodies) -> None or {reason} without changing anything; body_faults(body) -> [{code, '
    'code_name, entity, point_mm, features}] (IBody2.Check3); coincident_faces(a, b); rename_body(body, name) -> {name, refused, reason, via, pinned} (a body without a name of its own is '
    'called after the last feature that changed it, also when that name is passed again: it is then pinned through '
    'a temporary name, pinned; when SolidWorks does not take a name back the body keeps the temporary one: refused, '
    'part_changed true, name says what it is called now; a name another body carries in the history stays reserved; '
    'its own earlier default name goes through a temporary name, via). Cut or boss with a check: '
    "extrude_checked('cut'|'boss', sketch, end='blind'|'through_all'|'mid_plane'|{type, depth, body (up_to_body), "
    'face or face_ray (up_to_face, offset_from_face), offset}, depth=None, toward=[dx, dy, dz], draft=deg or '
    "{angle, outward}, scope=[bodies], merge=False (True, or a body name: that body only), guard=True (bodies "
    'outside the scope unchanged, no new bodies), expect={probes: [{origin, direction, hit_mm | miss, tol}], '
    'volume_delta: [min, max] (a cut is negative), bodies: n}, name=None) -> {ok, feature, flags, attempts}: the '
    'direction toward is tried first (a boss runs along the sketch normal, a cut against it, reverse flips both), '
    'every rejected variant is deleted again and its sketch kept. '
    "Rays: ray_cast(origins, directions, bodies=None, mode='first'|'all', faces=False) -> per ray "
    '{point, distance, normal, body, kind} or None, one native RayIntersections call per 1000 rays; '
    'height_map(origin, u, v, box=[a0, a1, b0, b1], step, w=None, bodies=None, out_path=None) -> first-hit '
    'distances, body indices and normals over a grid (.npz with out_path); face_id(face); rays of one direction go '
    'in tiles, each only to the bodies under it (ray_cast.last: rays_per_sec, bodies_tested). Tree: feature_index() -> '
    'names, find(type=, prefix=), position(name), feature(name), ids() of the top-level features in one '
    'walk, kept while GetFeatureCount stays; `with insert_at(before=name) as made:` rolls the bar back '
    'before name, runs the block, rolls it to the end (also after an error) and lists made.names by feature id; '
    'inside the block the newest feature is doc.Extension.GetLastFeatureAdded() (FeatureByPositionReverse(0) is the '
    'end of the tree while the bar is rolled back). '
    'Colours: set_rgb(target, '
    'rgb), save_as_copy(path, prefs). Traps: a COM property is not called (doc.GetTitle); ByRef out-parameters come '
    'back in a tuple (typed) or as VARIANT(VT_BYREF | VT_I4, 0) (dynamic); arrays of doubles go in as array_r8; '
    'GetErrorCode2 and GetExtremePoint return tuples; typed() keeps the dispatch the object came with, so for '
    'another interface of the same object (a sketch is also a feature) it calls other methods: use cast(); '
    'DeleteSelection2(1) deletes the children (use '
    'delete_features); GetEndConditionReference answers None without AccessSelections. Files and state: '
    'script_path runs a .py file under its own name; register_helpers(paths) runs helper files first in every '
    "call (compiled again only when they change; clear=true empties the list); namespace='session' keeps global "
    "names while the same document "
    'stays active (reset_namespace drops them; COM objects kept there go stale after a rebuild or restart). '
    'Output: print shows in RUNNING answers (last 5 lines) and get_executor_status (last 30). The answer has '
    'stdout, stderr, result, document (the part it ran on; document_path chooses it), changes (solid bodies added, '
    'removed, renamed, changed; sheet bodies apart in sheets_added, sheets_removed, sheets_renamed, sheets_changed; '
    'a body that kept its name and changed kind in became_sheet or became_solid; name_lost [{was, now}]: a body '
    'now called after a feature, rename_body(now, was) gives the name back; features added and removed among '
    'the last 24 of the tree; kernel_faults of the solid bodies it changed), feature_health when the feature count changed or the part rebuilt (new_warnings: what '
    'this server had not reported before), colour_rules when the part keeps colour rules (set_face_colors '
    'keep=true) and the script changed it, and memory (SolidWorks private GB, open documents, the warning once '
    'high); a failure has details.call_hint and details.script_location (file, line, source), and changes and '
    'feature_health as well when SolidWorks still answers (post_state read; unavailable otherwise: then call '
    'feature_health). result comes back as str(result): json.dumps it for a structured answer. '
    'Failure answers: combine and extrude_checked answer {ok: false, reason, part_changed} instead of raising, so '
    'check ok before going on; combine can also answer ok: false after making its feature (error_code set: the '
    'part changed). extrude_checked reasons: SELECTION_FAILED, NO_VARIANT_MATCHED, ROLLBACK_INCOMPLETE (the part '
    'changed); per attempt NO_FEATURE, FEATURE_ERROR, NO_CHANGE, PROBE_MISMATCH, VOLUME_OUT_OF_RANGE, BODY_COUNT. '
    'combine NOT_JOINABLE means the bodies do not join; a body with kernel faults (IBody2.Check3) gives '
    'PRECHECK_UNAVAILABLE from combine_check and combine goes on natively. modify_definition answers {ok, modified, error_code}, rename_body {name, refused, '
    'reason}. closest_point, extreme_point, body_by_name, cast, face_id and a ray that misses answer None; '
    'as_feature, as_body, as_sketch, feature_data, select and sketch_points_mm raise; insert_at(before=) and '
    '.position/.feature of feature_index() raise FEATURE_NOT_FOUND for an unknown name. robust_bbox returns a tuple '
    '({min, max}, report). feature_index() is an object, not a list: .names, len(), name in it, .find(), '
    '.position(), .feature(). Also in the namespace: select_by_id2 and select_by_ray (metres), get_modeler(sw), '
    'constants, math, os, json, pythoncom. '
    'Build helpers (features, bodies, planes, curves, surfaces, edges, print inserts): model_api_lookup("python_build"); '
    'assemblies: model_api_lookup("assembly"). '
    'Raw calls that worked on SW2026 where no helper exists: Delete Face, doc.Extension.InsertDeleteFace(option) '
    'with the faces selected (0 delete, 1 patch, 2 fill, 3 fill with tangent: swFaceDeleteOption_e; patch repairs '
    'faces with kernel faults); a copy of a body in place, FeatureManager.InsertMoveCopyBody2(0, 0, 0, 0, 0, 0, 0, '
    '0, 0, 0, True, 1) with the body selected with mark 1 (the copy is named after its feature, Body-Move/Copy1, '
    'until renamed); a sketch onto another plane, doc.Extension.ChangeSketchPlane(2, None) with the sketch and then '
    'the plane selected (mark 0); a sweep: sweep_checked (python_build) does it with checks; raw, select the path '
    'feature with IFeature.Select2(append, 4) before CreateFeature (mark 0 builds only a round profile; a path set '
    'only through ISweepFeatureData.Path was ignored and SelectByID2 with type "3DSKETCH" selected nothing); curves of a boundary surface (InsertNetBlend2): one 3D sketch per curve '
    '(selecting single segments of a multi-spline 3D sketch crashed SolidWorks); a part into a part without a '
    'link, IPartDoc.InsertPart3(path, 1 | 512 | 1048576, "") (solids, break the link, keep the look: body names '
    'and face colours come along, but every file holds the whole source); a body into another part with no link at '
    'all, IPartDoc.CreateFeatureFromBody3(body.Copy2(True), False, 1) (one body Imported<n> without colours, its '
    'faces in the order of the source faces; write a colour channel read back as round(v * 255) / 255: SolidWorks '
    'truncates, and 90/255 read back and written again keeps 89/255); a part opened without the "Open External '
    'Referenced documents" dialog, '
    'typed(sw, "ISldWorks").OpenDoc6(path, 1, 1, "", 0, 0) -> (doc, errors, warnings) (option 1: silent; the part '
    'becomes active); external references broken once, doc.Extension.BreakAllExternalFileReferences2(False) (True '
    'also inserts the features of the source part and rebuilds the whole tree: it hung a 1260-feature part). A '
    'tool whose faces or outline lie exactly on faces, edges or split lines of the target made every Boolean fail '
    '(kernel error 1058) and cuts make no feature: inset it by 0.03 mm.')

# The build helpers of execute_python in a topic of their own.
API['python_build'] = (
    'Build helpers of execute_python for a part without a shape program (6.45; mm and degrees; entities are objects '
    'or names; every creating helper takes name= and refuses a name in use with NAME_TAKEN; answers are {ok, '
    'feature, ..., part_changed} and a refusal has reason). Features: feature(name) -> IFeature or None in one '
    'FeatureByName (no walk: 5 s on 1500 features), exists(name), last_feature() (GetLastFeatureAdded, right also '
    'with the rollback bar moved), rename_feature(feature, name), rename_last(name). Tree (F7, 6.46.0rc18): '
    'suppress(names, state=True, dependents=False) (one EditSuppress2 for all: a suppressed feature takes its '
    'dependents along, also_changed; EditUnsuppress2 brings back the named ones only, dependents=True the rest too; '
    'a body back from a suppression comes under a default name and gets its own again, names_kept), '
    "set_sketch_plane(sketch, plane) ('Front', 'Top', 'Right' or a plane name; ChangeSketchPlane(2, None); previous "
    "names the planes it stood on), rollback_to(name | 'end'), reorder_feature(name, target, where='before'|'after'|"
    "'folder'|'top'|'end') (ReorderFeature by names: REFUSED before a feature it depends on, an absorbed sketch moves "
    'with its feature), group_features(names, folder) (a folder around those that follow one another, the others '
    'moved in keeping their order; MoveToFolder answered False on SW2026), folder_members(folder). The same as '
    'expert_tools commands with a checkpoint, the bodies compared (volume within 1e-5, faces, box), changes, the '
    'health of the tree and an undo call: suppress_features, set_sketch_plane (keeps the geometry by default: '
    'GEOMETRY_CHANGED puts the sketch back), group_features, reorder_feature (keep_geometry=True undoes a move that '
    'changes a body), rollback_to. Bodies: bodies(kind='
    "'solid'|'sheet'|'any', visible=None), body(name), volume(body) mm3, area(face | body) mm2, bbox(body, "
    "precise=False) -> {'min', 'max'} (a dict; precise uses robust_bbox), faults(body) (Check3 count), body_faults(body), "
    'snapshot() / diff(snapshot) (the changes the server reports, inside a script), copy_body(body, name, '
    'translate=), move_body(body, translate=, rotate={point, angles}, copy=False, name=) (InsertMoveCopyBody2; a '
    'copy is Body-Move/Copy1 until named), delete_bodies(bodies), mirror_bodies(bodies, plane, merge=False, '
    'names=None, name=None) (6.46.0rc44: InsertMirrorFeature2, bodies mark 256, plane mark 2 - Front, Top, Right, a '
    "plane or a planar face or ray hit; each mirror named names[i] or '<source>_mirror' and checked against its "
    'source: volume, mirrored centroid; merge joins a mirror touching its source under its name, one that does not '
    'touch makes no feature on SW2026); combine(..., keep_name=True) gives the first body '
    'a temporary name before the operation so the result can take its name (name_reserved when SolidWorks keeps it); '
    "combine takes union, difference, intersection as well. Planes and sketches: plane(name, origin=, normal=) | "
    "plane(name, points=(p0, p1, p2)) | plane(name, axis='x', value=) (three exact points, CreatePlaneThru3Points3; "
    'hidden with its points sketch by default), curve(name, points, closed=False) (one spline per 3D sketch), '
    "curves({name: points}), outline(name, plane, loops) on Front/Top/Right or a plane name: a loop is points (a "
    "polygon) or segments {'line': [a, b]}, {'arc': [a, mid, b]}, {'circle': [center, r]}, {'spline': [points]}; "
    "the answer names its regions; hide(names | 'sheets' | 'sketches' | 'planes' | 'all_reference'). 6.46.0rc43 "
    "(probed): plane(name, base=, offset=) a plane linked to base (Front, Top, Right, a plane name or object, a planar "
    'face or ray hit) at offset mm along its normal (Front +Z, Top +Y, Right +X, a face outward; read back, the side '
    "flipped when SolidWorks took the other); with sketch(plane | face | ray hit, name, hide=False) as s: draws in "
    'model mm (AddToDB, no automatic relations; a point off the plane raises PROFILE_FRAME_MISMATCH and deletes the '
    'sketch): s.line(a, b), s.polyline(points, closed=False), s.arc3(start, middle, end), s.circle(center, r), '
    's.ellipse(center, major_end, minor_end), s.spline(points, closed=False), s.centerline(a, b), s.point(p), '
    "s.offset(distance, segments=None, both=False, cap='arc') (SketchOffset2: a closed contour grows with distance > "
    '0 and shrinks below 0; an open chain goes to the side SolidWorks picks); after the block s.result {ok, feature, '
    'regions, contours [{closed, segments}], open_ends (model mm), entities, plane}. Surfaces (the '
    'compiler\'s own builders): skin(name, curves, dir2=()) (InsertNetBlend2), loft_surface(name, profiles, guides=()), '
    'planar_surface(name, outline=sketch | sheet=, at=), offset_surface(name, sheet, distance, toward=) (side checked '
    'by a ray), knit(name, sheets, solid=True, tolerance_mm=0.05), thicken(name, sheet, thickness, toward= | both=True), '
    "cut_with_surface(name, target, sheet, keep=), delete_face(faces, mode='patch'|'delete'|'fill'|'fill_tangent') "
    '(the volume of a solid or the area of a sheet and kernel faults, before and after; became_sheet names a solid '
    'the deletion left open). Sheets trimmed, extended, filled, faces replaced and moved (6.45.0rc11, '
    'each native call probed on SW2026; faces and edges are objects or edges() items; the answer has measured {before, '
    'after}: sheet areas, solid volumes, kernel faults; a result that fails its check is deleted again, deleted: true): '
    'trim_surface(name, sheet, tool, keep=point | remove=point) (one tool, a sheet, a plane or a sketch, and one piece '
    'per call, picked at the point of the sheet nearest to point: keep it inside the piece, away from the tool; '
    'WRONG_PIECE), extend_surface(name, edges, distance, linear=False) (edges of one sheet; a face extends at all its '
    "edges), fill_surface(name, edges, tangent_to=(), merge=False, solid=False) (tangent next to faces of the bodies "
    "named, of faces given or 'all', contact elsewhere; a patch of its own is the sheet name; merge knits it into the "
    'sheet, solid also closes it: NOT_SOLID), replace_face(name, faces, with_sheet, hide_sheet=True) (BODY_PAST_SHEET '
    "when the body reaches past its old box and the sheet), move_face(name, faces, distance= | translate=[dx, dy, dz] | "
    "rotate={'point': p, 'angles': [ax, ay, az]}) (a negative distance moves inward). "
    'Finishing pass (6.46.0rc26, probed): trim_surface(name, sheet, [tool, tool, ...], keep=point) trims with the '
    'tools one after the other (features <name>, <name>_2; a mutual trim and a second tool in one trim made no '
    'feature; a failed or raising step deletes the trims made, not_deleted and part_changed true when one stays); '
    "extend_surface(name, edges, up_to=plane | sheet | face) or up_to_point='Point1@Sketch' | vertex "
    "(end conditions up to surface and up to point, the target on mark 1); move_face(name, faces, rotate={'about': "
    "edge | reference axis name, 'angle': degrees}) (the axis on mark 4); fill_surface(..., curvature_to=bodies | "
    "faces | 'all') makes the patch curvature-continuous there and measures it: continuity per edge (g1_max_deg, "
    'g2_max_jump_per_mm; with merge or solid on the edges of the merged patch, 6.46.0rc40), CURVATURE_NOT_MET '
    'deletes it again, also when an edge cannot be measured. '
    "6.46.0rc46 (probed): split_line(name, sketch, faces= | body=, direction=None) splits faces by a 2D sketch "
    '(InsertSplitLineProject(False, False), sketch mark 4, faces mark 1; with body= the faces rays from the sketch '
    'meet; the projection runs both ways: a window beside a cylinder splits both sides) -> {faces_split, bodies '
    "{name: {faces_before, faces_after}}, new_faces}, NOTHING_SPLIT deletes it; skin_from_rays(name, body, frame="
    "{origin, u, v, direction=u x v}, box=[u0, u1, v0, v1], step, offset=0) a sheet over the real surface of a body: "
    'a grid of rays (at most 2500), one curve per row (name_R00..., hidden), a skin through them; every ray must hit '
    '(SKIN_RAYS_MISSED names them); fit {grid_max_mm, between_max_mm} (a 2 mm grid on R10: 0.028 mm between rays); '
    "move_face(name, faces, up_to=plane | face | sheet of one face, offset=0) moves faces to a surface (a translation "
    'with the end condition up to surface, the target on mark 8; they take its shape, offset mm short of it). '
    'Edges: edges(body, between=(feature A, feature B), of_feature=, '
    'near=[x, y, z], longer_than=) -> [{edge, edge_id, length_mm, features}], fillet(name, edges, radius), '
    'chamfer(name, edges, d1, d2=None, angle=45): a refusal names narrowest_face_mm and buildable_size_mm (tried and '
    'deleted again). 6.46.0rc42 (probed): edges(..., loop_of=face | ray hit | point) the edges of the loops of that '
    'face, each with outer True/False; convex=True | False the convex or concave edges with convexity and '
    'dihedral_deg (through the material: 90 at a box edge, 270 at the foot of a post; tangent edges are neither); '
    'tangent_chain=edge | item | point that edge and the edges continuing it tangentially (a top loop with corner '
    'fillets: 8 edges); edge_convexity(edge). fillet(name, edges, [(vertex point, r), ...]) is a variable radius '
    '(VarFillet; a radius at every vertex, blended smoothly; no radius between vertices through the API): the radii '
    'are read back from the definition (RADII_NOT_APPLIED deletes it) and measured on the fillet face (radii '
    '[{at, radius_mm, measured_mm}]); a refusal names buildable_share. split_edges=True (6.46.0rc51) makes a point '
    'between the vertices a vertex first: a split line across a flat face next to the edge, which stays on the face '
    '(split; POINT_OFF_EDGES, NO_FLAT_FACE; a refusal deletes the splits). near= measures a curved edge along it '
    '(6.46.0rc51; it took the chord). full_round(name, side1, middle, side2) (faces '
    'or ray hits) replaces middle by a round tangent to both sides (marks 2, 512, 4): radius_mm measured, volumes '
    'before and after. A body without a name of its own is called after the last feature that changed it: fillet, '
    'chamfer, move_body, delete_face and the sheet and face edits give it its name back (name_kept); '
    'keep_body_names(body_names_now()) does it '
    "after raw calls. extrude_checked ends at a sheet: end={'type': 'up_to_face', 'sheet': name} (or 'feature', or "
    "'plane': a reference plane name; a boss also ends at a sheet of many faces with {'type': 'up_to_body', 'body': "
    "sheet}, a cut never does on SW2026); when "
    "no variant builds the answer has diagnosis (target_coverage of rays from the profile, target_faults, "
    "profile_on_target_edges: profile points on edges of the target, PROFILE_ON_TARGET_EDGES, inset 0.03 mm) and "
    "fallback='report' tries a blind extrusion to the measured depth and deletes it, 'use' keeps it. "
    "extrude_checked(..., merge=<body name>) joins that body only (merge=True joins whatever the boss touches: two "
    'named blocks became one body named after the feature); its guard (guard=True) rejects a variant that changes a '
    'body outside the scope (any existing body for an unmerged boss) or adds bodies: OTHER_BODIES_CHANGED, NEW_BODIES '
    "(a merge with a body the boss does not touch, a cut that splits its body; expect={'bodies': n} allows it). "
    "composite_curve(name, pieces, hide=True) (6.46.0rc47, probed): a composite curve from sketches (one chain each), "
    'sketch segments or edges and edges() items that meet end to end, all on mark 1 (segments on mark 0 and whole '
    'sketches on mark 0 or 1 made none); PIECES_DROPPED deletes a curve shorter than its pieces (SolidWorks left a '
    'sketch apart from the others out without an error); a sweep_checked path, sampled along its edges. '
    "trim_mutual(name, sheets, keep=[point of each sheet], sew=True) (6.46.0rc51, probed): the sheets trimmed by "
    'each other as a mutual trim does, made of standard trims by copies of the others (<name>_1, ...; SolidWorks\' '
    'own one keeps a fixed piece of every sheet through the API) and knitted into the sheet <name>; checked by area, '
    'points and shared edges (POINT_OFF_SHEET, POINT_ON_THE_CUT, WRONG_PIECE, NOT_SEWN delete it again). '
    'trim_surface picks its piece in the standard view that faces the sheet (6.46.0rc51: a sheet seen edge-on in '
    'the current view made no trim). '
    "Sweeps (F4, 6.46.0rc18): sweep_checked(kind='boss'|'cut', path, diameter= | profile=, scope=, merge=, expect=, "
    "name=, guard=True, piece_mm=15, fallback='report'|'use'|'none'): path a 2D or 3D sketch (curve() makes one) "
    'or a curve feature (a helix, a curve through points, a composite curve; 6.46.0rc31), '
    'diameter a round profile without a sketch (CircularProfile), profile a closed sketch at the start of the path; '
    'the path is selected as a feature object with mark 4 (never ISweepFeatureData.Path: ignored, the sweep runs '
    'along whatever sketch is selected). Checks: path length x profile area (a new body equals it within 1 '
    '%, a cut removes and a merged boss adds at most that: VOLUME_OFF_PATH), rays from five points of the path '
    '(inside the swept body, emptied by a cut: OFF_PATH), the guard, expect; a failed sweep is deleted again. A new '
    'body takes name as a name of its own. NO_FEATURE comes with diagnosis: tightest_bend against profile_radius_mm '
    '(BEND_TIGHTER_THAN_PROFILE: a 1.5 mm hairpin under a 4 mm tube), PATH_NOT_ONE_CHAIN, and for a round profile '
    "the path swept in pieces of piece_mm (pieces, failed_pieces); fallback='use' keeps the pieces when all build "
    '(<name>_Piece<k>, sketches <name>_Path<k>). create_swept_member and model.tube use the same native sweep. '
    "Revolves (F4, 6.46.0rc21): revolve_checked(kind='boss'|'cut', sketch, axis=None, angle=360, scope=, merge=, "
    'expect=, name=, guard=True, reverse=False): sketch a closed profile; axis None takes its one centerline, else a '
    'reference axis name or a sketch with one line (a reference axis <name>_Axis is made through it: a line of '
    'another sketch is no revolve axis on SW2026). Natively FeatureRevolve2; a cut is made only with Merge=True and '
    'the scope bodies take mark 1 (mark 8 of extrusions gives no cut and a new body for a merged boss); the command '
    'revolve_boss takes cut=true. Checks: area x centroid distance x angle of the regions (Pappus; nested contours '
    'by the odd-even rule, a hole adds nothing: hole_regions; a new body within 1 %, a cut removes and a merged boss '
    'adds at most that: VOLUME_OFF_AXIS), a point of the profile turned by half the angle inside a boss, and for a '
    'cut one probe point in material emptied (OFF_AXIS only when every probe point was in material and stays: under '
    '360 degrees SolidWorks chooses the side; about_axis_skipped when the rays tell nothing), the guard, expect; a '
    'failed revolve is deleted again, and on an exception the revolve and the axis made for it go too. '
    'NO_FEATURE diagnosis: NO_CLOSED_REGION, NO_AXIS, SEVERAL_CENTERLINES, PROFILE_CROSSES_AXIS (a centerline across '
    'a profile splits it into regions on both sides), CUT_MISSES_BODIES (the same revolve builds as a body). '
    "Lofts (F4, 6.46.0rc31): loft_checked(kind='boss'|'cut', profiles, guides=None, scope=, merge=, expect=, name=, "
    'guard=True, closed=False, volume_tolerance=0.05): profiles two or more closed sketches in order (mark 1, then '
    'InsertProtrusionBlend2 or InsertCutBlend; a 3D sketch of one closed contour is selected as that contour, no '
    'estimate), guides sketches or curve features (mark 2). Checks: between profiles on parallel planes a new body '
    'holds at least the frustum h/3 (A1 + A2 + sqrt(A1 A2)) of their areas less volume_tolerance (exactly it between '
    'similar sections, more between dissimilar ones: a rectangle 40 x 10 to a square 10 x 10 reads 1.07; a square '
    'lofted to itself turned 45 degrees 0.90, VOLUME_OFF_SECTIONS names the twist; a cut or a merged boss is not '
    'checked against it), kernel faults the loft added (old faults of a body do not count), the guard, expect; a '
    'failed loft is deleted again. PROFILE_NOT_CLOSED, PROFILE_SEVERAL_CONTOURS (a 3D sketch); NO_FEATURE with '
    'PROFILE_SEVERAL_REGIONS or PROFILES_IN_ONE_PLANE. extrude_checked (also its fallback="use"), sweep_checked, '
    'revolve_checked and loft_checked give the new body of an unmerged boss name as a name of its own (result_body, '
    'read after the feature took its name; body_rename when SolidWorks refuses the name). '
    'Curvature and smoothness (V4, V3, 6.46.0rc24; ISurface.EvaluateAtPoint, 0.2 ms a point): curvature(face, '
    'point=None) -> {point_mm, normal, k1_per_mm, k2_per_mm, r1_mm, r2_mm, direction1, direction2, mean_per_mm, '
    'gaussian_per_mm2, kind: flat|cylindrical|convex|concave|saddle} at the point of the face nearest to point '
    '(signs for the outward normal: positive is convex; a face may run against its surface, FaceInSurfaceSense); '
    'surface_grid(face, n=12) -> {uv_bounds, n, samples: rows of {point_mm, normal, k1, k2, mean} or None outside '
    'the trimmed face}; smoothness(body | faces, grid=12, edges=True) -> {faces: [{body, face, surface, samples, '
    'k_min_per_mm, k_max_per_mm, mean_min_per_mm, mean_max_per_mm, ripples (sign changes of the mean curvature along '
    'the grid lines), max_mean_change_per_mm2, max_change_at_mm}], edges: [{faces, g1_max_deg, g2_max_jump_per_mm, '
    'at_mm, kind: corner|kink|tangent|smooth}], summary} (planes skipped; at most 5000 faces); inspect_model(smoothness='
    '{bodies, grid, edges}) answers the same. '
    'Inserts for printing (F8, 6.46.0rc17; host a list of bodies the pocket runs through, 6.46.0rc32: one insert '
    'joined from a piece of each, a pocket in each, HOST_NOT_UNDER_OUTLINE): insert_and_pocket(host, outline, plane, '
    'floor, clearance=0.10, '
    "inset=0.03, extra_bodies=(), names={'insert', 'pocket'}, direction=None, min_wall_mm=None, keep_failed=False) "
    "cuts an insert out of a copy of host inside outline (one polygon [[x, y, z], ...] on plane, or {'circle': "
    '[center, r]}; the plane on or outside the host surface, the insert top is that surface) down to floor (a depth '
    'in mm under the plane, a sheet body the floor follows, or a plane) and makes its pocket in host: clearance at the '
    'walls, the insert rests on the floor; inset moves the insert outline off edges and split lines of the host '
    '(kernel error 1058 on the car body); extra_bodies join the insert. Natively two boss tools to the floor, a copy of host '
    'intersected with one, host minus the other, every body keeps its name. A refused step rolls everything back '
    '(step, reason, details: the diagnosis of extrude_checked or combine). The answer has volumes and checks: faults, '
    'overlap_mm3, insertion (rays back along direction), walls (gap_min_mm against clearance, host_wall_min_mm below '
    'the rim), thickness (insert_min_mm, host_floor_min_mm; checked against min_wall_mm when given); a failed check '
    'rolls back too unless keep_failed=True. insert_fit(insert, host, direction, clearance=None, min_wall_mm=None) '
    'runs those checks on any insert and host. 6.46.0rc25: outline may be one loop of segments as outline() takes '
    "them, [{'line': [a, b]}, {'arc': [a, mid, b]}, {'spline': [points]}], sampled into a polygon 0.005 mm off the "
    "curves (a spline as a Catmull-Rom curve through its points, close to the SolidWorks spline); floor {'offset': d} "
    'lies d mm under the host surface: the host faces under the outline offset into the host as a hidden sheet '
    '<insert>_Floor the tools end at, so an insert under a curved face has one thickness. A dict, list or '
    'number left in result also comes back as data.result_json. expert_tools describe execute_python lists every name '
    'of the namespace.')

# Reading, placing and delivering an assembly.
API['assembly'] = (
    'Assemblies (6.46; mm and degrees). An assembly program (6.46.0rc4) is '
    "execute_model_code code: asm = assembly(name); c = asm.part(name, path, at=[x, y, z], rotate=None, fixed=None) "
    "(placed at once); d = asm.define(name, path) and asm.place(d, name, at=, rotate=, fixed=) for more instances; "
    "asm.check.no_interference(ignore=[(a, b)], min_clearance=0), asm.check.clearance(a, b, min=, max=), "
    'asm.check.mass(max_kg=). Mates (6.46.0rc6): c.plane(name) (\'Front\', \'Top\', \'Right\' or a named plane), '
    'c.axis(name) and c.port(name) address named reference geometry of a placed component; asm.mate.coincident(a, '
    'b, align=None, name=None), concentric(a, b), parallel(a, b), perpendicular(a, b), distance(a, b, mm), angle(a, '
    'b, degrees), lock(c1, c2) make one SolidWorks mate each in program order, named name (default '
    '<kind>_<a>_<b>); align is None (closest), \'aligned\' or \'anti_aligned\'; a distance with a plane is signed: '
    'positive puts b on the side the normal of a (of the plane) points to; between two axes it is the shortest '
    'distance of the lines (SolidWorks does not make them parallel). A port gives coincident with a port its '
    'coordinate system (origins together, every turn free), coincident with a plane and distance its plane, the '
    'other kinds its Z axis (concentric of two axes is their coincident mate: turn and slide stay free). fixed=None '
    'fixes a component without mates; a mated one is free (at is where the solver starts) except the first declared '
    'of a group of mated components none of which is fixed. Every mate is checked (error code, solve state, the '
    'measured intent to 0.001 mm and degree, the mates made before it: a later mate can turn a component over '
    'without an error); a failing one is deleted again and create answers MATE_FAILED (cause, error_code, '
    'error_name, measured) and leaves no file, edit answers it with history for revert. create and edit answer '
    'mates {count, holding, items, free_components}; analyze measures each mate on the placements (mates '
    '[{satisfied, residual}]) and warns MATE_DISAGREES_WITH_PLACEMENT (the free component moves; between two fixed '
    'ones the mate fails) and MATE_ENTITY_UNKNOWN. Ports: model.port(name, origin, axis, x_axis=None) in a shape '
    'program; add_port(name, origin, axis, x_axis=None) in a script on a part without one -> {ok, port, features, '
    'frame}: the coordinate system name, its Z axis name_Axis, the plane name_Plane normal to it (hidden; on a part '
    'with a shape program it warns PART_HAS_PROGRAM: an edit of the program refuses features made outside it). '
    "6.46.0rc48 (probed): c.point(name) a reference point of the part, made by add_point(name, at=[x, y, z]) in a "
    'script on the part (a 3D sketch point and InsertReferencePoint(swRefPointSketchPoint), hidden; {ok, point, '
    'features, at_mm}): coincident with a plane, an axis or a point, distance from a plane; distance(a, b, mm, '
    'min=, max=) and angle(a, b, degrees, min=, max=) are limit mates (LimitDistance: solved at the value, the range '
    "bounds dragging; min <= value <= max); asm.mate.width((c.plane('l'), c.plane('r')), (d.plane('l'), "
    "d.plane('r')), name=None) centres d between the two planes of c (WidthSelection, TabSelection, centred; checked "
    'by the middle planes). asm.mate.gear(a, b, ratio, reverse=False) couples two turning components; screw, rack, cam '
    'and slot mates are not made. What moves, and the checks of a mechanism: topic mechanisms. '
    'Checks run again only where something changed (reused_pairs; changed_only=False measures every pair), a pair that '
    'cannot be measured is unknown and never a pass (also one that crosses, touches or lies in an open mesh of a graphics '
    'part: name a pair that rests there in ignore), narrowest names the tightest pairs, and cancel_operation stops them '
    'with what they have. The parts can be tried before they are built: analyze with document_path, part_programs='
    "{component: program file} and poses=[{joint: value}] answers overlaps and clearances of the changed parts in the "
    'assembly as it stands. '
    'Subassemblies and motion (6.46.0rc8): a component that is an assembly moves as one rigid body; its parts are '
    'named sub-1/part-1, placed in the frame of the root assembly (get_model_context: children of the component), '
    'and interference, clearance, inspect_model and motion take their bodies. In a program asm.port(name, origin, '
    'axis, x_axis=None) gives the assembly a port of '
    'its own (mated as sub.port(name) where it is a subassembly); asm.pattern(seeds, count, step=(x, y, z) | '
    'axis=((point), (direction)), angle=, name=\'{seed}_{i}\') and asm.mirror(seeds, plane=\'Right\', '
    'part_plane=\'Right\', name=\'{seed}_mirror\') add independent instances placed by matrices (a mirror needs a '
    'part symmetric about part_plane; a native component pattern would move its instances with the seed); '
    'j = asm.joint(name, moving, axis=c.port(name) | c.axis(name) | ((point), (direction)), kind=\'turn\' | '
    '\'slide\') and asm.check.motion(j, angles=range(0, 360, 15) | travel=[mm], min_clearance=0, ignore=[(a, b)]) '
    'measure the moving components position by position against the others without moving the model and answer a '
    'summary: {passed, margin_mm (the least clearance before the first contact), closest {position, clearance_mm, '
    'a, b}, first_contact {position, between, pairs} (narrowed by bisection) or null, contacts {count, runs '
    '[[from, to]], pairs} or null, positions {count, from, to, step}}; touching counts as contact; analyze '
    'measures the same on the draft solids of the part programs (a subassembly: of its record). '
    'Script helpers: motion(moving, axis=(component, axis or port) | ((point), (direction)), angles= | travel=, '
    'min_clearance_mm=0, ignore=None) answers the same and every position [{position, clearance_mm (0 in an '
    'overlap), overlap_mm3, pairs}], children(c); component(name) finds nested components. '
    'Top down (6.46.0rc11): d = asm.parameter(name, value) declares a parameter of the assembly program (a number; '
    'the parameters argument of analyze, create and edit overrides it, as model.parameter in a shape program); '
    'c = asm.part_from_program(name, code_path | code=, output_path, parameters={part parameter: value}, at=, '
    'rotate=, fixed=) places a part its shape program builds (code_path and output_path relative to the folder of '
    'the assembly); parameters go to the model.parameter declarations of the part program: pass values of '
    'asm.parameter (the shared parameters). create builds the parts first (an output_path built by the same program '
    'and values is reused, another answers PART_EXISTS before any change; a failed create removes the parts it '
    'built); analyze drafts them from their programs. An edit (parameters={name: value}, patch or code) rebuilds only '
    'the parts whose program text or parameters changed (plan.parts_rebuild; parts [{component, file, action}]), '
    'with the assembly closed meanwhile (an open part with unsaved changes answers PART_DIRTY first), makes a mate '
    'on a rebuilt part again only when it no longer holds, measures '
    'the checks again and answers baseline {changed [{check, passed [before, after], clearance_mm, overlap_mm3, '
    'new_overlaps, gone_overlaps, mass_kg, margin_mm, first_contact}], unchanged}: what changed against the last '
    'run. An edit with no change measures again after a part was edited by its own program (PART_CHANGED_OUTSIDE '
    'for a part program). revert puts back the assembly and the part files the edit rebuilt (parts_restored). '
    'Files of one name: SolidWorks takes an open document by its file name alone, so beside an open copy or archive of the '
    'project an assembly would silently get the parts of that folder. create, edit, revert and opening the assembly refuse '
    'then (DOCUMENT_NAME_TAKEN, details.close lists what to close); one that shows such files already is named and neither '
    'edited nor exported (COMPONENT_OTHER_FILE, as after opening it by hand: close it without saving and open it again, create with replace=true '
    'makes it anew); two files of one name do not go into one assembly (FILE_NAME_TWICE). '
    'asm.part_from_program(name, from_part=body, keep=cutter, clearance=0.2, output_path=, code_path | code=None): the '
    'removable piece that the cutter keep of the program of body takes out of it, clearance mm smaller on every side of the '
    'joint, placed where body stands; code goes on from the piece (a component named as the part). Its program is the '
    'program of body and model.piece: an edit of body rebuilds both. Shared geometry of part programs: model.include. '
    'asm.pocket(host, tool, depth, clearance=0.25, up=\'Y\', name=None) (6.46.0rc60): a pocket in host (a part of '
    'asm.part_from_program) for tool: the footprint of the draft of tool seen along up (assembly axes), grown by '
    'clearance, cut from the lowest point of tool up depth mm (and 1 mm on) into the bodies of host it meets; place '
    'tool where it sits, depth into host. The outline and the cut go into the program of host, so an edit that '
    'changes tool or its place cuts again (pockets [{name, bodies, removed_mm3, floor_mm, renamed}] in the answer: '
    'the cut body of host takes the name of the pocket); POCKET_NO_EFFECT when tool does not reach into host. '
    'Master part (6.46.0rc16): m = asm.master(name, code_path | code=, output_path) places, fixed at the '
    'origin, a part its shape program builds that holds the skeleton (model.parameter, model.plane, model.port, curves '
    'and sheets; MASTER_HAS_SOLIDS for a solid): its parameters are the shared parameters of the assembly '
    '(m.parameter(name) -> value; the parameters argument sets them, as for asm.parameter), m.point(name) is a port '
    'origin or a plane point in assembly mm (at=m.point(\'hub\')), and m.plane/axis/port(name) mate parts to the '
    'skeleton. An edit of a master parameter rebuilds the master part, the parts whose values follow, moves what '
    'stands on its points and makes again every mate SolidWorks calls broken (a rebuilt port breaks the mates on it). '
    'The '
    'program makes no in-context references; in a script, with edit_component(c) as edit: (EditPart2 on enter, '
    'EditAssembly on exit, also on an error) edit.part is the IModelDoc2 of the part to make features through, and '
    'edit.result {ok, component, part, entered_ms, references, references_added, part_changed} names the external '
    'references a feature on another component made (save the assembly to keep the change). '
    'Paths are taken from the folder of the assembly. mode="analyze" needs no SolidWorks: '
    'the box of every component from the shape program of its part (COMPONENT_GEOMETRY_UNKNOWN without one), the '
    'pairs whose boxes overlap (possible interference), of them draft_overlaps, draft_unknown (a pair that crosses or '
    'touches an open mesh) and only_boxes (not drawn whole), and the draft_clearance_mm of every clearance check, to an '
    'open mesh too (open_mesh names it); mode="create" with output_path=<.SLDASM> builds it in one '
    'call and measures the checks (checks_passed); mode="edit" with document_path, expected_revision and code or '
    'patch makes the fewest native changes (plan: remove, add, move, fix, release; analyze with document_path and '
    'patch shows the plan first); mode="revert" puts the state before the last edit back. The record is '
    '<assembly>.shape.json (program names to components, which keep the names SolidWorks gives them). '
    'Make one by hand: expert create_new_assembly, then '
    'save_document(filepath=<.SLDASM>); open_document opens one silently with every component fully resolved. '
    'get_model_context of an assembly answers assembly {revision, component_count, components [{name, file, at, '
    'rotate, fixed}] in tree order, mates [{name, type, error}], free_components (neither fixed nor fully defined), '
    'files}; components=[names] adds their full records '
    "(path, configuration, axes, constrained); detail='revision' the revision alone. Script helpers (execute_python "
    'with document_path of the .SLDASM): components(recursive=False) -> IComponent2 in tree order; component(name) '
    '-> IComponent2 or None; component_info(name=None) -> records; transform_of(c) -> {component, at, rotate, '
    'axes, fixed}; add_component(path, at=[x, y, z], rotate=None, fixed=True) -> {ok, component, file, at, rotate, '
    'fixed, placed, part_changed}: a relative path is taken from the folder of the saved assembly; rotate is '
    "('y', 90), [('x', 90), ('z', 30)] (turns about the assembly axes through the component origin, in order) or "
    "{'axes': [x row, y row, z row]} (the images of the part axes); add_components([{path, at, rotate, fixed}, "
    '...]) inserts many in one AddComponents3 -> {ok, components, part_changed}; FILE_NOT_FOUND, NOT_A_MODEL and '
    'INVALID_PLACEMENT refuse before any change, PLACED_ELSEWHERE says the placement read back differs; '
    'set_flexible(c, flexible=True) -> {ok, component, solving, constrained} (a subassembly solves its own mates '
    'here, CompConfigProperties6 with its referenced configuration kept; NOT_A_SUBASSEMBLY for a part, '
    'CONFIGURATION_UNREADABLE when the configuration cannot be read; 6.46.0rc33; the assembly revision follows the '
    'flexibility and the parts inside a flexible one, and its STEP holds it as a definition of its own, 6.46.0rc38; '
    'an instance the change left without a solution, as SolidWorks leaves an unmated one turned rigid again, is '
    'solved again in place, solved_again, and NO_SOLUTION names what stays unsolved with the call back, '
    '6.46.0rc41); '
    'set_transform(c, at=None, rotate=None) -> {ok, component, at, rotate, moved_mm, turned_deg} (None keeps it; '
    'Transform2, rebuild, read back; a fixed component moves too); fix(c, state=True) -> {ok, component, fixed}; '
    'bodies_of(c) -> temporary copies of its bodies in assembly coordinates (volume, bbox and distance take them); '
    'interference(targets=None, min_clearance_mm=0.1, max_pairs=200, manager=False) -> {overlaps [{a, b, '
    'volume_mm3}], too_close [{a, b, clearance_mm, points_mm}] (touching faces are clearance 0), pruned_by_box, '
    "passed} on copies of the bodies; manager=True also asks SolidWorks' interference manager (about 1.5 s) and "
    'answers agrees; clearance(a, b) -> {relation, clearance_mm, overlap_mm3, points_mm}; mate(kind, a, b, '
    'value=None, align=None, name=None, min=None, max=None) with a, b = (component, feature name: plane, axis, port '
    "or point), a component for a lock, for kind='width' a = (component, [plane, plane]) the walls and b = "
    '(component, [plane, plane]) the tab -> {ok, mate, kind, error_code, error_name, solved, measured, constrained} or {ok: False, reason: '
    'MATE_FAILED, cause, error_code, removed: true}; ref(c, feature_name) -> the IFeature in the assembly context '
    '(a raw CreateMate entity) or None; mates(component=None) -> [{name, kind, alignment, components, entities '
    '[{component, type, point_mm, direction}], value_mm | value_deg, error (0 when it holds)}]; free_motion(c, step_mm=1, '
    'step_deg=10) -> {free, held, coupled, moved_together [{component, motions}], restored} of move_x, move_y, move_z, '
    'turn_x, turn_y, turn_z (trial Transform2 writes about the component origin; everything the solver took along is put '
    'back, FREE_MOTION_NOT_RESTORED names what is not). c is a component or its '
    'name. SolidWorks names a component after its file (block-1, block-2); a name of your own does not survive '
    'reopening. A script on an assembly answers changes: components_added, components_removed, components_moved '
    '[{component, moved_mm, turned_deg}], components_fixed, components_released, components_state, parts_changed, '
    'mates_added, mates_removed, mates_failing. observe_model takes an assembly (expected_revision from '
    'get_model_context or "current"): every visible component, components=[names] for a close-up; export_model '
    '(exact revision) writes model.step, stl/<part>.stl per part in the coordinates of that part (the frame it is '
    'printed in), model.3mf with appearance=true, and manifest.json with components (placement) and parts '
    '(instances; print files: topic printing). get_model_context(detail="revision", parts=true) reads every part of it in one '
    'call (revision, errors, faces). inspect_model of an assembly takes interference (component names in bodies) and body_pairs whose '
    'endpoints are {"component": name} (min/max_clearance_mm, fit_check); without a check it lists the components '
    '(volume, box); motion={moving: [components], axis: {component, feature} | {point, direction}, angles: [deg] | '
    'travel: [mm], min_clearance_mm, ignore: [[a, b]]} (6.46.0rc15) turns or slides them without moving the model '
    'and answers the summary of asm.check.motion (verbose=true: every position). expert split_part_to_assembly(document_path, groups={part: [bodies]}, directory, assembly_path, '
    'link="none") makes a part file per group of bodies of a saved multibody part (copies of its own bodies only, '
    'no external reference; names, colours and the colour rules for them kept; about 0.4 s and 43 KB per part of 6 '
    'bodies of a 60-body source of 640 KB) and an assembly of them fixed in place; link="derived" keeps the parts '
    'following the source (every file then holds the whole source). feature_health has an assembly section; part tools answer ASSEMBLY_NOT_SUPPORTED; checkpoints '
    '(and execute_python checkpoint=true) cover parts only. Raw calls that '
    'worked on SW2026: IAssemblyDoc.AddComponents3, FixComponent/UnfixComponent with the component selected by '
    'Select4(False, ISelectionMgr.CreateSelectData(), False), IComponent2.Transform2 = '
    'IMathUtility.CreateTransform(16 numbers: the rows of the part axes, the translation in metres, 1, 0, 0, 0), '
    'GetBodies3(0, None) -> (bodies, ...) in part coordinates, CreateMateData(type) (swMateType_e: coincident 0, '
    'perpendicular 2, parallel 3, distance 5, angle 6, lock 16) + typed I*MateFeatureData (EntitiesToMate = '
    'VARIANT(VT_ARRAY | VT_DISPATCH, [IComponent2.FeatureByName(name), ...]), MateAlignment, Distance m or Angle rad '
    'with FlipDimension) + CreateMate (a contradicting mate stays in the tree with error 47: delete it), '
    'IFeature.ModifyDefinition(data, doc, None) to change one; Transform2 written to a mated component and '
    'EditRebuild3: the solver keeps only what the mates leave free.')

HISTORY_DEPTH = 3     # Saved states kept per part for mode="revert".
# Highlighted faces: a yellow that no body colour of the palette is close to.
HIGHLIGHT_RGB = (255, 214, 0)


def history_directory(path):
    return path.parent / '.solidworks-mcp-history' / path.stem


def unpark_replaced(path, parked, automation=None):
    """H-10: put the part a failed create with replace=true moved into the history back in place (file and record);
    its history entry goes, the history is as it was. True when the file is back."""
    if 'held_by' in parked:
        from .held_replacement import put_old_back
        return put_old_back(automation, path, parked)
    entry = Path(parked['history'])
    try:
        shutil.copyfile(entry, path)
        record = json.loads(entry.with_suffix('.shape.json').read_text(encoding='utf-8'))
        record.pop('native_file_sha256', None)
        atomic_json_write(str(Path(path).with_suffix('.shape.json')), record)
        for stale in (entry, entry.with_suffix('.shape.json')):
            stale.unlink(missing_ok=True)
        return Path(path).is_file()
    except OSError:
        return False


def history_entries(path):
    """Saved earlier states of a part, oldest first; only pairs this module wrote."""
    folder = history_directory(path)
    if not folder.is_dir():
        return []
    # Ordered by the sequence number in the name: clock resolution cannot order quick edits.
    return sorted((entry for entry in folder.glob('*.SLDPRT')
                   if entry.stem.split('-')[0].isdigit() and entry.with_suffix('.shape.json').is_file()),
                  key=lambda entry: int(entry.stem.split('-')[0]))


def keep_history(path, checkpoint, record, checksum):
    """Keep the state before a committed edit so it can be restored without another rebuild."""
    folder = history_directory(path)
    folder.mkdir(parents=True, exist_ok=True)
    existing = history_entries(path)
    sequence = int(existing[-1].stem.split('-')[0]) + 1 if existing else 1
    entry = folder / f'{sequence:08d}-{uuid.uuid4().hex[:8]}.SLDPRT'
    shutil.move(str(checkpoint), entry)
    atomic_json_write(str(entry.with_suffix('.shape.json')), {**record, 'native_file_sha256': checksum})
    for old in history_entries(path)[:-HISTORY_DEPTH]:
        for stale in (old, old.with_suffix('.shape.json')):
            try: stale.unlink()
            except OSError: pass
    return entry


def release_undo(doc):
    """Drop the native undo history after a committed mutation.

    Every feature created or deleted stays in SolidWorks' undo list; over a long
    session that is gigabytes of committed memory. The committed state is on
    disk and the previous one in the edit history, so undo data is not needed.
    """
    try:
        doc.ClearUndoList()
    except Exception:
        pass


def memory_warning(warnings, app=None):
    """Tell the caller before SolidWorks runs out of committed memory; returns the memory state.

    The state travels with every mutation answer (memory): SolidWorks memory, its growth since the
    session started and during the last rebuild, the open documents (app, on the STA) and the thresholds.
    """
    try:
        from .session_identity import solidworks_memory
        state = solidworks_memory(app)
        settle_after_restart(state)
        if state and state.get('warning'):
            warnings.append({'code': state['warning'], **{k: v for k, v in state.items() if k != 'warning'}})
            # The advice stands once in an answer, in the warning; memory keeps the numbers.
            state = {key: value for key, value in state.items() if key != 'action'}
        return state
    except Exception:
        return None


# 6.46.0rc52: after an automatic restart the private memory at the end of the next build is kept. SolidWorks above the
# limit again with less growth than this since then means one build needs about as much as the limit (a large
# document), and a restart would come back at every build.
RESTART_LOOP_GROWTH_GB = 1.
_after_restart = {}             # 'pending' after an automatic restart, then 'settled_gb' at the end of the next build.


def settle_after_restart(state):
    """At the end of a build (memory_warning): the private memory of SolidWorks after the first build that follows an
    automatic restart, for the restart-loop check of prepare_build_memory."""
    if _after_restart.get('pending') and state and state.get('solidworks_private_gb') is not None:
        _after_restart.update(pending=False, settled_gb=state['solidworks_private_gb'], at=time.time())


def _guard_log(decision, state=None, limit=None, source=None):
    """One line of solidworks_mcp.log for every decision of the memory guard: memory, limit, source, documents. A
    guard turned off decides nothing: its line is DEBUG (get_executor_status shows auto_restart_source off)."""
    if state is None:
        logger.debug('Memory guard: %s', decision)
        return
    memory = state.get('solidworks_private_gb')
    logger.info('Memory guard: %s (SolidWorks %s, limit %g GB from %s, open documents %s)', decision,
                'not read' if memory is None else f'{memory:g} GB', limit, source,
                state.get('open_documents', 'unknown'))


def prepare_build_memory(automation):
    """Before a create or edit: mark SolidWorks memory, and restart SolidWorks between builds when it holds more than
    the limit of session_identity.auto_restart_limit: by default half the physical memory, 4-24 GB (6.46.0rc52; a
    fixed 10 GB before, and still when the physical memory cannot be read). SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB sets
    a number of GB, or 0 or off to disable it. Returns an info warning or None (SKIPPED and RESTARTED carry
    before_gb, limit_gb and limit_source); every decision is one line of solidworks_mcp.log.

    SolidWorks keeps about 2 GB per large build (15.9 GB seen after a session of builds); 64-bit SolidWorks has no
    limit of its own, only the commit limit of the system. Parts are saved after every mutation and edits require a
    clean part, so the restart loses nothing; the edit reopens its document afterwards. Unsaved documents of the user
    stop the restart. No restart under a session lease (R5), while an assembly program builds its parts
    (assembly_parts.no_restart), with several documents open (R10), or when SolidWorks grew less than 1 GB since the
    end of the build that followed the last automatic restart: one build needs about as much as the limit, and the
    restart would come back at every build.
    """
    try:
        from .session_identity import AUTO_RESTART_VARIABLE, auto_restart_limit, mark_memory, solidworks_memory
        limit, source = auto_restart_limit()
        result = None
        if limit is None:
            _guard_log(f'off ({AUTO_RESTART_VARIABLE}={os.environ.get(AUTO_RESTART_VARIABLE)!r}), memory not read')
        else:
            state = solidworks_memory(getattr(automation, '_sw_app', None)) or {}
            private = float(state.get('solidworks_private_gb') or 0)
            documents = state.get('open_documents')
            numbers = {'before_gb': state.get('solidworks_private_gb'), 'limit_gb': limit, 'limit_source': source}
            skipped = {'code': 'SOLIDWORKS_AUTO_RESTART_SKIPPED', **numbers}
            settled = _after_restart.get('settled_gb')
            decision = 'below the limit, no restart' if state else 'memory not read, no restart'
            if private > limit:
                from .session_owner import holds
                # The lease of the session that builds does not stop a restart before its own build.
                leased = holds(getattr(automation, '_lease_token', None))
                if leased:
                    # R5: a session holds the lease of SolidWorks: no restart under its work.
                    result = {**skipped, 'session_owner': leased,
                              'message': f"SolidWorks is leased by {leased['label']!r}: not restarted"}
                    decision = f"not restarted, leased by {leased['label']!r}"
                elif getattr(automation, '_hold_restart', None):
                    # 6.46.0rc14: an assembly program closed its assembly to rebuild its parts (through MCP on
                    # 6.46.0rc13 SolidWorks was restarted under the rebuild of one of them): not a moment between
                    # builds.
                    result = {**skipped, 'message': f"{automation._hold_restart}: SolidWorks was not restarted in "
                                                    'the middle of it'}
                    decision = f'not restarted, {automation._hold_restart}'
                elif documents and documents > 1:
                    # R10: open documents hold memory by design (about 0.6 GB each); a restart would close the user's
                    # documents for nothing, so it only warns.
                    result = {**skipped, 'open_documents': documents,
                              'message': f'{documents} documents are open, so SolidWorks was not restarted: close the '
                                         'ones not needed (expert_tools close_document) or run expert_tools '
                                         'restart_solidworks with save_unsaved=true'}
                    decision = f'not restarted, {documents} documents open'
                elif settled is not None and private - settled < RESTART_LOOP_GROWTH_GB:
                    # 6.46.0rc52: the restart loop of a document larger than the limit.
                    result = {**skipped, 'after_restart_gb': settled,
                              'message': f'A restart would not help: the build after the last automatic restart '
                                         f'already left SolidWorks at {settled:g} GB (limit {limit:g} GB, {source}). '
                                         f'Set {AUTO_RESTART_VARIABLE} higher, or to off, in the environment of the '
                                         'MCP server and restart the server'}
                    decision = f'not restarted, {settled:g} GB after the build that followed the last restart'
                else:
                    restarted = automation.restart_solidworks(discard_unsaved=False)
                    done = bool(restarted.get('success'))
                    if done:
                        _after_restart.clear()
                        _after_restart['pending'] = True
                    result = {'code': 'SOLIDWORKS_AUTO_RESTARTED', **numbers, 'restarted': done,
                              **({} if done else {'message': restarted.get('message')})}
                    decision = 'restarted SolidWorks' if done else f"restart refused: {restarted.get('message')}"
            _guard_log(decision, state, limit, source)
        mark_memory()
        return result
    except Exception as exc:
        logger.warning('Memory guard failed: %s', exc)
        return {'code': 'SOLIDWORKS_AUTO_RESTART_FAILED', 'message': str(exc)[:300]}


def expect_progress(runtime, path, mode):
    """Publish the expected duration of the operation from the build history of the part (ETA)."""
    try:
        expected = expected_duration(path, mode) if path else None
        runtime.operation_expectation = ({'expected_total_sec': expected, 'operation_started_at': time.time()}
                                         if expected else None)
    except Exception:
        pass


def write_source(data, source_path, text):
    """get_model_context(source_path=...): the embedded program into a local file; path and hash only.

    An existing file is replaced only when it already holds the same program; a file with other
    text (local changes) is preserved and the call refused.
    """
    if not isinstance(text, str):
        raise ProgramError('NATIVE_MAPPING_MISSING', 'The active document has no embedded shape program')
    path = Path(source_path) if isinstance(source_path, str) else None
    if path is None or not path.is_absolute():
        raise ProgramError('INVALID_PATH', 'source_path must be an absolute file path')
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    if path.exists():
        try:
            same = source_sha256(path.read_text(encoding='utf-8-sig')) == source_sha256(normalized)
        except (OSError, UnicodeDecodeError):
            same = False
        if not same:
            raise ProgramError('OUTPUT_EXISTS', 'source_path holds another text; it is preserved: choose a new path',
                               source_path=str(path))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(normalized, encoding='utf-8', newline='\n')
    data.pop('source', None)
    return {'source_path': str(path), 'source_sha256': source_sha256(normalized),
            'source_bytes': len(normalized.encode('utf-8'))}


def finalize_warnings(warnings, program=None, accept=None, previous=None):
    """warning_id, acceptance, new flag and order of the warnings of an answer: (kept, accepted ids)."""
    from ..shape_warnings import finalize
    return finalize(warnings, program, accept, previous)


def source_sha256(text):
    """SHA-256 of the exact program text (UTF-8, LF line ends); compares a local file with the embedded program."""
    if not isinstance(text, str):
        return None
    return hashlib.sha256(text.replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')).hexdigest()


def program_text(code, code_path):
    """The program of a call: code, or the text of code_path."""
    if code_path is None:
        return code
    if code is not None:
        raise ProgramError('INVALID_ARGUMENT', 'code_path replaces code: pass one of them')
    return read_code_path(code_path)


def read_code_path(code_path):
    """The program text of a local file: execute_model_code(code_path=...) instead of code."""
    path = Path(code_path) if isinstance(code_path, str) else None
    if path is None or not path.is_absolute():
        raise ProgramError('INVALID_PATH', 'code_path must be an absolute path of a program file')
    if not path.is_file():
        raise ProgramError('CODE_PATH_NOT_FOUND', 'The program file does not exist: ' + str(path))
    if path.stat().st_size > 600000:
        raise ProgramError('PROGRAM_LIMIT', 'The program file is larger than 600 KB')
    try:
        from ..program_include import ProgramText
        return ProgramText(path.read_text(encoding='utf-8-sig'), folder=path.parent)    # model.include looks beside it
    except UnicodeDecodeError as exc:
        raise ProgramError('INVALID_ENCODING', 'The program file must be UTF-8 text') from exc


def source_diff(before, after, limit=60):
    """Changed lines between the embedded program and a new one: count and a short unified diff."""
    import difflib
    if not isinstance(before, str) or not isinstance(after, str):
        return None
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), 'embedded', 'new', n=0,
                                      lineterm=''))
    return {'changed_lines': changed_line_count(before, after), 'diff': lines[:limit],
            **({'diff_truncated': True} if len(lines) > limit else {})}


def record_timings(path, mode, timings, keep=12):
    """Durations of the last builds of a part, beside it: the ETA of the next long operation."""
    try:
        target = history_directory(Path(path)) / 'timings.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            entries = json.loads(target.read_text(encoding='utf-8'))
            entries = entries if isinstance(entries, list) else []
        except (OSError, ValueError):
            entries = []
        entries.append({'mode': mode, 'total_ms': timings.get('total'), 'at': time.time(),
                        'phases': {k: v for k, v in timings.items() if k not in {'components', 'total'}}})
        atomic_json_write(str(target), entries[-keep:])
    except Exception:
        pass


def expected_duration(path, mode):
    """Median duration (s) of the last builds of this part in this mode, or None."""
    try:
        entries = json.loads((history_directory(Path(path)) / 'timings.json').read_text(encoding='utf-8'))
        totals = sorted(e['total_ms'] for e in entries[-5:] if e.get('mode') == mode and e.get('total_ms'))
        return round(totals[len(totals) // 2] / 1000, 1) if totals else None
    except Exception:
        return None


def previous_warning_ids(path):
    """warning ids the last commit stored in the sidecar of the part, or None."""
    try:
        return json.loads(Path(path).with_suffix('.shape.json').read_text(encoding='utf-8')).get('warning_ids')
    except (OSError, ValueError, AttributeError):
        return None


def size_of(use):
    """{'used', 'limit', 'share'} write_record answers, None from a stand-in for it."""
    return use if isinstance(use, dict) and use else None


def committed_state(automation, doc, record):
    """{'observed': ...} for the sidecar: the revision the answers name and what it
    is made of; {} when it cannot be read."""
    try:
        from .revision_state import observed_entry
        from .shape_parametric import observed_state
        from .part_color import colour_facts
        with read_scope(automation):
            colour = colour_facts(doc)
            return {'observed': observed_entry(observed_state(doc, record)), **({'part_color': colour} if colour else {})}
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return {}


def body_health_warnings(automation, doc, native, names=None, report=None):
    """A body the kernel rejects cannot be exported: say so with the mutation, not at delivery.

    Every fault (up to 20 a body) carries its kernel code, entity kind, point and the components
    that meet there; the action names them and the plane they touch in. names limits the check.
    report takes {'checked', 'faulty'} when the check ran (after_build.settle).
    """
    try:
        from .model_inspection import kernel_faults, fault_action
        with command_scope(automation.app):
            faulty = kernel_faults(automation, doc, native.get('ownership'), names=names)
    except Exception:
        return []
    if report is not None:
        report.update(checked=None if names is None else sorted(names), faulty=[item['body'] for item in faulty])
    return [{'code': 'NATIVE_BODY_INVALID', **item, 'action': fault_action(item)} for item in faulty]


def built_mesh_warnings(automation, doc, native, drafted, warnings, names, report):
    """MESH_NOT_MANIFOLD of the bodies just built; a body the kernel rejects has its own warning already."""
    from .mesh_health import mesh_warnings
    faulty = {item.get('body') for item in warnings if item.get('code') == 'NATIVE_BODY_INVALID'}
    if faulty:
        names = (names if names is not None else
                 {str(com_get(body, 'Name')) for body in automation._get_solid_bodies(doc) or []}) - faulty
    return mesh_warnings(automation, doc, native, drafted, names, report)


def settled_warnings(warnings, native, kernel, meshes):
    """The warnings the finished part still bears out (after_build.settle)."""
    from ..after_build import settle
    faulty = [item.get('body') for item in warnings if item.get('code') == 'MESH_NOT_MANIFOLD']
    checked = meshes.pop('checked', None) if meshes else None
    kept, _ = settle(warnings, native, kernel or None,
                     {'checked': checked, 'faulty': faulty + list(kernel.get('faulty') or ())} if checked else None)
    return kept


def keep_part_draft(source, program, drafted):
    """The draft of the part just built stays on disk for the assemblies it stands in."""
    try:
        from .part_drafts import keep_built
        keep_built(source, program, drafted)
    except Exception:
        logger.info('The draft of the part is not kept', exc_info=True)


def measured_warnings(native, previous=None):
    """What the build measured about itself (after_build.measured)."""
    from ..after_build import measured
    try:
        return measured(native, previous)
    except Exception:
        return []


DRAFT_MISMATCH_MM = .1        # Draft and native extents of an exact draft body differ by more: warn.
SYMMETRY_DRAFT_MM = 1e-3      # A draft body symmetric about X = 0 within this...
SYMMETRY_NATIVE_MM = .01      # ...whose native |min X| and |max X| differ by more is reported.


# Stages that are SolidWorks building the change itself; the rest is what
# the server does around it.
NATIVE_STAGES = ('native_update', 'delete', 'rebuild', 'native_build', 'native_create')


def overhead_hint(timings):
    """{stage, ms, share, native_ms} when the stages around the native change took more than half of an edit: the
    costliest of them, so the next call can skip it (observe=false, validation='fast'). None otherwise."""
    if not isinstance(timings, dict):
        return None
    stages = {name: value for name, value in timings.items() if isinstance(value, (int, float)) and name != 'total'}
    total = sum(stages.values())
    native = sum(stages.get(name, 0) for name in NATIVE_STAGES)
    if total < 10000 or total - native <= total / 2:
        return None
    stage, spent = max(((name, value) for name, value in stages.items() if name not in NATIVE_STAGES),
                       key=lambda pair: pair[1])
    advice = {'observe': 'observe=false', 'working_view': 'observe=false', 'checks': "validation='fast'",
              'mesh_check': "validation='fast' (export_model checks the mesh anyway)",
              'readback': "validation='fast'", 'appearance': 'fewer model.appearance rules'}.get(stage)
    return {'stage': stage, 'ms': spent, 'share': round(spent / total, 2), 'native_ms': native,
            **({'advice': advice} if advice else {})}


def paint_scope(before, after, working):
    """The bodies an edit repaints (R-04): those it changed, or None (every face) when the program mirrors bodies or
    the change covers most of the part."""
    from .appearance import _mirror_planes
    try:
        if _mirror_planes(working):
            return None
    except Exception:
        return None
    components = working['native'].get('components', {})
    changed = changed_body_names(before, after, components)
    every = {name for item in components.values() for name in item.get('bodies', [])}
    if not changed or len(changed) * 2 >= len(every):
        return None
    return sorted(changed)


def assembly_editable(path):
    """H-22: document_editable of an assembly: true with a program record beside it (execute_model_code edits it)."""
    from .assembly_program import read_assembly_record
    try:
        record = read_assembly_record(path) if path else None
    except Exception:
        record = None
    return {'document_editable': bool(record),
            'document_editable_meaning': 'assembly_program' if record else 'no_assembly_program'}


def stale_footprints(record):
    """[{component, part, built_with, now}] of the footprints of a part whose source program changed since the part
    was built."""
    found = []
    for item in ((record or {}).get('program') or {}).get('footprints') or []:
        try:
            current = json.loads(Path(item['part']).with_suffix('.shape.json').read_text(encoding='utf-8'))
            now = (current.get('program') or {}).get('program_hash')
        except (OSError, ValueError, KeyError):
            now = None
        if now != item.get('program_hash'):
            found.append({'component': item.get('component'), 'part': item.get('part'),
                          'built_with': item.get('program_hash'), 'now': now})
    return found


def draft_for_checks(program, budget=20.):
    """Draft solids of a compiled program for the checks of a native answer; None when unavailable."""
    if not program:
        return None
    try:
        from ..shape_draft import draft_components
        return draft_components(program, time_budget=budget)
    except Exception:
        return None


def _straight_path(nodes, geometry):
    """Whether a sweep runs along straight runs with bends (its draft is as good as that of a pipe)."""
    path = nodes.get(geometry['seeds'][geometry['roles']['path']]) or {'geometry': {}}
    return path['geometry'].get('bend_radius') is not None or len(path['geometry'].get('points') or []) == 2


def _smooth_components(program):
    """Components whose body contains a smooth loft of three or more sections or a curved sweep.

    Their draft joins neighbouring stations with straight spans, so the native body may bulge past it.
    """
    nodes = {node['id']: node for node in (program or {}).get('nodes') or []}
    smooth = set()
    for name, node in nodes.items():
        g, kind = node['geometry'], node['kind']
        if ((kind == 'sectioned_solid' and len(g.get('sections') or []) > 2 and g.get('spans') != 'linear') or
                (kind in {'variable_tube', 'tube'} and len(g.get('points') or []) > 2) or
                (kind == 'sweep' and not _straight_path(nodes, g)) or
                # SolidWorks passes a skin through its curves its own way (SURFACE_OFF_DRAFT tells by how much).
                kind in {'boundary_surface', 'loft_surface'} or
                kind == 'loft_outlines' and len(g['seeds']) > 2 or
                kind in {'loft'} and g.get('spans') == 'smooth'):
            smooth.add(name)
    changed = True
    while changed:
        changed = False
        for name, node in nodes.items():
            if name not in smooth and set(node['geometry'].get('seeds') or []) & smooth:
                smooth.add(name)
                changed = True
    return smooth


def extent_warnings(body_state, native, program=None, drafted=None):
    """Warnings about the extents of a built part, with the mutation that built it.

    NATIVE_EXTENT_DISAGREES: IBody2.GetExtremePoint missed an extreme the tessellation shows (the
    answer already carries the corrected value). NATIVE_EXTENT_ASYMMETRIC: a body the draft makes
    symmetric about X = 0 has unequal native |min X| and |max X|. DRAFT_NATIVE_EXTENT_MISMATCH: an
    exact draft body and the native body differ by more than 0.1 mm on a side.
    """
    from .model_inspection import EXTENT_WARNING_MM
    from .shape_parametric import feature_owners
    from ..after_build import TUBE_EXTENT_MM, one_per_body, rounded, tubular
    owners = feature_owners((native or {}).get('ownership'))
    warnings, tubes = [], tubular(program)
    for item in (body_state or {}).get('extent_disagreements') or []:
        component = owners.get(item.get('feature'), item.get('feature'))
        # 0.03 mm on every bent tube hid the one of 0.14 mm.
        if abs(float(item.get('delta_mm') or 0.)) <= (TUBE_EXTENT_MM if component in tubes else EXTENT_WARNING_MM):
            continue
        warnings.append({
            'code': 'NATIVE_EXTENT_DISAGREES', 'body': item.get('body'), 'axis': item['axis'], 'side': item['side'],
            'native_mm': item['native'], 'corrected_mm': item['value'], 'delta_mm': item['delta_mm'],
            'native_point': item.get('native_point'), 'corrected_point': item.get('point'),
            'face_index': item.get('face_index'), **({'component': component} if component else {}),
            'action': (f"IBody2.GetExtremePoint gave {item['axis']} {item['side']} {item['native']:g}, the body's "
                       f"tessellation reaches {item['value']:g}: the extents in this answer, inspect_model and "
                       'export_model use the corrected value; nothing to change in the program')})
    warnings = one_per_body(warnings)
    boxes = {body['name']: body['bbox'] for body in (body_state or {}).get('bodies') or [] if body.get('bbox')}
    if drafted is None or not program or not boxes:
        return warnings
    try:
        from ..shape_draft import item_bounds
        components = (native or {}).get('components') or {}
        smooth, unsure, cut_back = _smooth_components(program), {}, rounded(program)
        for name, item in drafted.items():
            if item.get('consumed_by') is not None:
                continue
            # An estimate reaches past the body (35 mm on a hull part); it proves nothing about the build.
            exact = not item.get('estimated') and not (
                item.get('solid') is None and ((getattr(drafted, 'meta', None) or {}).get('timed_out') or
                                               name in ((getattr(drafted, 'meta', None) or {}).get('failed') or {})))
            bounds = item_bounds(item)
            names = (components.get(name) or {}).get('bodies') or []
            if bounds is None or not names or any(n not in boxes for n in names):
                continue
            low = [min(boxes[n]['min'][i] for n in names) for i in range(3)]
            high = [max(boxes[n]['max'][i] for n in names) for i in range(3)]
            draft_low, draft_high = [float(v) for v in bounds[0]], [float(v) for v in bounds[1]]
            sides = []
            for i in range(3):
                for side, value, predicted, sign in (('min', low[i], draft_low[i], -1.), ('max', high[i], draft_high[i], 1.)):
                    outward = (value - predicted) * sign
                    if -outward > DRAFT_MISMATCH_MM + cut_back.get(name, 0.) or (
                            outward > DRAFT_MISMATCH_MM and name not in smooth):
                        sides.append({'axis': 'XYZ'[i], 'side': side, 'native_mm': round(value, 4),
                                      'draft_mm': round(predicted, 4), 'delta_mm': round(value - predicted, 4)})
            if not exact:
                if sides:
                    unsure[name] = max(abs(side['delta_mm']) for side in sides)
                continue
            if sides:
                warnings.append({
                    'code': 'DRAFT_NATIVE_EXTENT_MISMATCH', 'component': name, 'bodies': names, 'sides': sides[:6],
                    'action': ('the built body and its exact draft differ by more than 0.1 mm: a native feature '
                               'did not build as drafted (a cut stopped short, a Boolean kept or lost a piece) or a '
                               'native extent is wrong; look at these sides before export')})
            if (abs(draft_low[0] + draft_high[0]) <= SYMMETRY_DRAFT_MM and
                    abs(abs(low[0]) - abs(high[0])) > SYMMETRY_NATIVE_MM + cut_back.get(name, 0.)):
                warnings.append({
                    'code': 'NATIVE_EXTENT_ASYMMETRIC', 'component': name, 'bodies': names,
                    'native_x_mm': [round(low[0], 4), round(high[0], 4)],
                    'draft_x_mm': [round(draft_low[0], 4), round(draft_high[0], 4)],
                    'action': ('the draft is symmetric about X = 0 but the built body is not: one side lost or '
                               'gained material natively, or a native extent is wrong; compare both sides')})
        if unsure:
            warnings.append({
                'code': 'DRAFT_ESTIMATED', 'components': list(unsure)[:8], 'delta_mm': round(max(unsure.values()), 3),
                'action': ('the draft of these bodies is an estimate (an upper bound), so its extents say nothing about '
                           'the build: check the sizes that matter with inspect_model or probe_model')})
    except Exception:
        pass
    return warnings


def invalid_body_followup(warnings, document, revision):
    """recommended_actions and the drafted touching faces for every NATIVE_BODY_INVALID warning."""
    contacts = [w for w in warnings if w.get('code') == 'COPLANAR_UNION_CONTACT']
    for warning in warnings:
        if warning.get('code') != 'NATIVE_BODY_INVALID':
            continue
        involved = set(warning.get('involved_components') or warning.get('components') or [])
        related = [w for w in contacts if involved & set(w.get('components') or [])] or contacts
        if related:
            warning['draft_contacts'] = [{key: w[key] for key in ('warning_id', 'components', 'plane', 'planes',
                                                                  'at_mm', 'kind') if key in w} for w in related[:4]]
            from .model_inspection import prefer_contact_pairs
            prefer_contact_pairs(warning, related)
            involved = set(warning.get('involved_components') or []) | {n for pair in warning['component_pairs']
                                                                        for n in pair}
        actions = []
        if document and revision:
            actions.append({'tool': 'execute_model_code', 'why': 'Undo the edit that produced the invalid body',
                            'arguments': {'mode': 'revert', 'document_path': document, 'expected_revision': revision}})
        if involved:
            actions.append({'tool': 'get_model_context', 'why': 'Definitions of the components that meet at the faults',
                            'arguments': {'components': sorted(involved)[:8]}})
        warning['recommended_actions'] = actions
    return warnings


def skin_warnings(program, drafted):
    """NEAR_COINCIDENT_CUT for every thin skin a difference of the draft leaves behind."""
    meta = getattr(drafted, 'meta', None) or {}
    lines = program.get('component_lines') or {}
    calls = program.get('component_call_lines') or {}
    found = []
    for skin in meta.get('skins') or []:
        body, seen = skin['cut'], set()
        while drafted.get(body, {}).get('consumed_by') and body not in seen:
            seen.add(body)
            body = drafted[body]['consumed_by']
        found.append({
            'code': 'NEAR_COINCIDENT_CUT', 'component': skin['cutter'], 'body': body, 'cut': skin['cut'],
            'target_component': skin['target_component'], 'gap_mm': skin['gap_mm'], 'at_mm': skin['at_mm'],
            **({'normal_axis': skin['normal_axis']} if skin.get('normal_axis') else {}),
            **({'line': lines[skin['cutter']]} if skin['cutter'] in lines else {}),
            **({'call_line': calls[skin['cutter']]} if skin['cutter'] in calls else {}),
            'action': (f"a face of {skin['cutter']} stops {skin['gap_mm']} mm short of a parallel face of "
                       f"{skin['target_component']}: the native body keeps a skin that thin or fails to build. "
                       'Move or extend the cutter past the face, or keep a gap of at least the wall thickness')})
    return found


def body_facts(automation, doc, names):
    """{body: {face_count, bbox, volume_mm3}} of the named bodies; exact extents, in one command scope."""
    if not names:
        return {}
    from .model_inspection import body_extents, exact_bbox
    wanted = set(names)
    facts = {}
    with read_scope(automation):
        bodies = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(doc)}
        bodies = {name: body for name, body in bodies.items() if name in wanted}
        # Same extents as the answer (cached per native state), so the deltas agree with the boxes.
        extents = body_extents(automation, doc, bodies)
        for name, body in bodies.items():
            props = automation._body_mass_props(body, 'mm') or {}
            bbox = extents[name][0] if name in extents else exact_bbox(body)
            facts[name] = {'face_count': int(com_get(body, 'GetFaceCount')), 'bbox': bbox,
                           'volume_mm3': props.get('volume_exact')}
    return facts


def body_changes(before, after):
    """Bodies whose geometry an edit changed: face count, volume and extents before and after."""
    changes = []
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name), after.get(name)
        if old is None or new is None:
            changes.append({'body': name, 'status': 'added' if old is None else 'removed'})
            continue
        bbox_delta = [round(b - a, 4) for a, b in zip(old['bbox']['min'] + old['bbox']['max'],
                                                       new['bbox']['min'] + new['bbox']['max'])]
        volume = [old.get('volume_mm3'), new.get('volume_mm3')]
        item = {'body': name, 'face_count': [old['face_count'], new['face_count']],
                'volume_mm3': [round(v, 3) if v is not None else None for v in volume],
                'bbox_delta_mm': bbox_delta}
        if None not in volume:
            item['volume_delta_mm3'] = round(volume[1] - volume[0], 3)
        if (old['face_count'] != new['face_count'] or any(abs(v) > 1e-4 for v in bbox_delta) or
                (None not in volume and abs(volume[1] - volume[0]) > 1e-6 * max(1., abs(volume[0])))):
            changes.append(item)
    return changes


def failure_causes(exc, program):
    """Program warnings of a failed native build, and those about the component that failed.

    Only the second list is a likely cause: a warning about another component must not
    send the caller to the wrong place.
    """
    predicted = program_warnings(program, draft_for_checks(program)) if program else []
    details = getattr(exc, 'details', None) or {}
    failed = {details.get('component')} | {item.get('component') for item in details.get('features') or []
                                           if isinstance(item, dict)}
    causes = [w['component'] + ': ' + w['code'] + '; ' + w['action'] for w in predicted
              if w.get('component') in failed]
    return predicted, causes


def failure_trace(exc):
    """Tracebacks are for unexpected exceptions; validation errors explain themselves."""
    if os.environ.get('SOLIDWORKS_MCP_DEBUG') == '1' or not isinstance(exc, ProgramError):
        return {'traceback': traceback.format_exc()}
    return {}


def stored_recipes(record):
    """Saved components keep the native recipe they were built with."""
    recipes = {}
    for node in record['program']['source_graph']['nodes']:
        geometry = node['geometry']
        if node['kind'] == 'sectioned_solid':
            recipes[node['id']] = geometry.get('profile_representation', 'trig_halves')
        elif node['kind'] == 'tube' and len(geometry['points']) == 2:
            # Straight tubes saved before the cylinder recipe stay sweeps.
            recipes[node['id']] = geometry.get('recipe', 'tube_sweep_v1')
        elif node['kind'] in {'tube', 'variable_tube'}:
            # Interpolated paths saved before the chord rule keep the direction their curves were solved in.
            recipes[node['id']] = geometry.get('recipe', 'path_v1')
            if geometry.get('bend_radius') is not None and not recipes[node['id']].startswith('pipe_'):
                # A pipe of equation curves; a tube turned into a pipe by an edit is a new one.
                recipes[node['id']] = 'pipe_' + recipes[node['id']]
        elif node['kind'] in {'rounded_prism', 'prism'}:
            # Prisms saved as extrusions keep their native features.
            recipes[node['id']] = geometry.get('recipe', 'prism_extrude_v1')
        elif node['kind'] == 'cut_with_surface':
            # Cuts saved before 6.46.0rc68 leave their cutting sheet in the part.
            recipes[node['id']] = geometry.get('recipe', 'surface_cut_v1')
    return recipes


# Errors of a program that no parameter value changes: declared_parameters does not run it again.
VALUE_INDEPENDENT_ERRORS = {'PROGRAM_SYNTAX', 'PROGRAM_LIMIT', 'DRAFT_COMPLEXITY_LIMIT', 'DUPLICATE_COMPONENT',
                            'DUPLICATE_PARAMETER', 'UNKNOWN_COMPONENT', 'EMPTY_PROGRAM'}


def declared_parameters(code, attempts):
    """The parameters a program declares, with their defaults: run at each set of values in turn (None: the defaults;
    a callable is called when its turn comes), the unknown names of a set left out.

    a patch whose program is valid only at the requested values (a window
    sized by Extension - 65 is negative at the default 55) failed before the requested Extension=100 was applied;
    analyze then reported the default. The error of the last set is raised when no set runs."""
    error = None
    for values in attempts:
        if error is not None and error.code in VALUE_INDEPENDENT_ERRORS:
            break
        if callable(values):
            try:
                values = values()
            except Exception:
                break                       # the current values cannot be read: the first error stands
        try:
            return run_program(code, values)['parameters']
        except ProgramError as exc:
            error = exc
            unknown = set(exc.details.get('names') or []) if exc.code == 'UNKNOWN_PARAMETER' else set()
            if unknown and values:
                try:
                    return run_program(code, {k: v for k, v in values.items() if k not in unknown})['parameters']
                except ProgramError as again:
                    error = again
    raise error


def edited_program(record, code, patch, parameters, current_values):
    """Compile the requested revision of an embedded program.

    current_values is a callable: native parameter values are read only when needed.

    code replaces the program and takes its own parameter defaults. A patch or
    a parameter-only edit keeps the current native values, except where the
    patch itself changes a declared default.
    """
    from ..program_include import like, of_record
    # Without a change the program runs as it built the part; an edit takes the included files as they are now.
    source = of_record(record, built=code is None and patch is None and parameters is None)
    if patch is not None or (code is None and getattr(source, 'known', None) and not source.built):
        # A shared file declares its defaults as a patch does: a changed one holds.
        code = like(apply_patch(source, patch), source) if patch is not None else source
        defaults = {k: v['default'] for k, v in
                    declared_parameters(code, [None, lambda: {**current_values(), **(parameters or {})}]).items()}
        stored = {k: v['default'] for k, v in record['program']['parameters'].items()}
        keep = {k: v for k, v in current_values().items() if k in defaults and defaults[k] == stored.get(k)}
        parameters = {**keep, **(parameters or {})}
    elif code is None:
        code = source
        parameters = {**current_values(), **(parameters or {})}
    code = like(code, source)
    program = run_program(code, parameters, recipe_versions=stored_recipes(record))
    return code, program, changed_line_count(source, code) if isinstance(source, str) else None


def edit_plan(reconcile):
    return {'would_rebuild': [n for n in reconcile['build'] if n not in reconcile['added']],
            'would_add': reconcile['added'], 'would_remove': reconcile['deleted'],
            # 6.46.0rc66: components moved in the program order are built again at their new place.
            **({'would_move': reconcile['moved']} if reconcile.get('moved') else {}),
            'preserved_count': len(reconcile['preserve']),
            'added_parameters': reconcile['added_parameters'],
            **({'removed_parameters': reconcile['removed_parameters']} if reconcile.get('removed_parameters') else {}),
            'edit_strategy': ('dependency_reconcile' if reconcile['remove'] or reconcile['build'] or
                              reconcile['added_parameters'] else 'definition_update')}


CHEATSHEET_ARGUMENTS = 90     # characters of the argument list of one constructor in the cheatsheet


# Specialised constructors (6.46.0rc58) named in the cheatsheet without their arguments: it stays near 3.5 KB.
CHEATSHEET_NAMES_ONLY = ('pipe', 'helix', 'sweep', 'torus', 'scale', 'thread', 'relief', 'pattern_inlay', 'footprint', 'folder', 'groove_run',
                         'on_surface', 'surface_holes', 'channel', 'include', 'only', 'grow', 'piece',
                         'split_region', 'trim_sheet', 'part_color', 'accept_warning', 'surface_point', 'path_point',
                         'path_tangent', 'face_anchor', 'anchored_extrude', 'print_settings', 'print_group', 'print_option')


def examples_of(constructor):
    """{name: code} of the examples for 'model.<name>': its own ones, or else the shortest that calls it."""
    name, found = constructor.removeprefix('model.'), API['examples']
    own = [key for key in found if key == name or key.startswith(name + '_')]
    others = sorted((key for key in found if f'{constructor}(' in found[key]), key=lambda key: len(found[key]))
    return {key: found[key] for key in own or others[:1]}


def cheatsheet():
    """About 3.5 KB: every constructor signature, the enum values and the sandbox rules."""
    signatures = {}
    for name, text in API['constructors'].items():
        method = name.removeprefix('model.')
        if method in CHEATSHEET_NAMES_ONLY:
            continue
        head = text.split(' -> ')[0].split(';')[0].strip()
        # The key is the method, the value its arguments without brackets and spaces: the summary stays near 3 KB
        # as constructors are added.
        if head.startswith(method + '(') and head.endswith(')'):
            head = head[len(method) + 1:-1]
        head = head.replace(', ', ',')
        if len(head) > CHEATSHEET_ARGUMENTS:
            # The rest of a long list (surface_panel) is in the constructor text.
            head = head[:CHEATSHEET_ARGUMENTS].rsplit(',', 1)[0] + ',...'
        signatures[method] = head
    return {'unit': 'mm; Y up, X width, Z depth; frame/place in radians',
            'constructors': signatures,
            'values': {'combine.operation': 'union|difference|intersection', 'axis': 'X|Y|Z, dome also -X|-Y|-Z',
                       'mirror.plane': 'Right X=0|Top Y=0|Front Z=0', 'spans': 'smooth|linear|auto',
                       'edges': "'all'|{'planar_loop':{'axis','side':min|max}}|{'between':[A,B]}|"
                                "{'faces_between':[A,B]}"},
            'sandbox': 'no imports/classes/with; def, lambda, loops (<= 50000 steps); '
                       'range <= 10000; _names reserved; parameters: sin cos sqrt tan hypot radians degrees; '
                       'numbers: atan atan2 asin acos floor ceil exp log',
            'also': ' '.join(CHEATSHEET_NAMES_ONLY) + ": model_api_lookup('model.<name>')",
            'more': 'topics pitfalls workflow examples templates all'}


class ShapeProgramOperations:
    def model_api_lookup(self, topic="index"):
        from ..shape_templates import INDEX, TEMPLATES, USAGE
        api = {**API, 'limits': limits()}
        template = str(topic).removeprefix('template:').removeprefix('template_')
        if topic == 'templates':
            return self._result(True, "Shape program templates", data={'templates': INDEX, 'usage': USAGE})
        if str(topic) != template and template in TEMPLATES:
            item = TEMPLATES[template]
            return self._result(True, "Shape program template", data={
                'template': template, 'purpose': item['purpose'], 'bodies': item['bodies'],
                'clearance_pairs': [list(pair) for pair in item['fits']], 'code': item['code']})
        if topic == 'cheatsheet':
            return self._result(True, "Shape program cheatsheet", data=cheatsheet())
        if topic == 'index':
            data = {'topics': list(api) + ['templates', 'all', 'cheatsheet'], 'constructors': API['constructors'],
                    'limits': api['limits'],
                    'coordinate_system': API['coordinate_system'], 'code': API['code'],
                    'hint': "topic='cheatsheet' is a 3 KB summary; read 'pitfalls' before the first model; "
                            "topic='all' (about 165 KB) returns every topic"}
        elif topic == "all":
            data = {**api, 'templates': {**INDEX, 'usage': "model_api_lookup('template:<name>') returns the code"}}
        elif topic in api:
            data = {topic: api[topic]}
        elif 'model.'+topic.removeprefix('model.') in API['constructors']:
            name = 'model.'+topic.removeprefix('model.')
            shown = examples_of(name)
            data = {name: API['constructors'][name], **({'examples': shown} if shown else {})}
        else:
            import difflib
            known = (list(API) + ['all', 'templates'] + ['template:' + name for name in TEMPLATES] +
                     [name.removeprefix('model.') for name in API['constructors']])
            close = difflib.get_close_matches(str(topic).removeprefix('model.'), known, n=4, cutoff=.5)
            return self._error("UNKNOWN_API_TOPIC", f"Unknown topic {topic!r}",
                               details={'did_you_mean': close, 'topics': list(API) + ['templates', 'all'],
                                        'constructors': [n.removeprefix('model.') for n in API['constructors']]},
                               recommended_actions=[{'tool': 'model_api_lookup',
                                                     'arguments': {'topic': close[0] if close else 'index'},
                                                     'why': 'Closest known topic' if close else 'Lists every topic'}])
        return self._result(True, "Shape program API", data=data)

    def get_model_context(self, include_source=False, check_edit_compatibility=False, source_path=None,
                          document_path=None):
        if not self.is_connected:
            result = self.connect()
            if not result.get("success"):
                return result
        if document_path is not None:
            # D5: describe exactly this part (a call with the wheel path used to answer for the active body); the
            # server activates the document that was active before again after the answer.
            if not isinstance(document_path, str) or not Path(document_path).is_absolute():
                return self._error('INVALID_PATH', 'document_path must be an absolute saved part path')
            from .shape_observation import activate_target
            try:
                activate_target(self, document_path)
            except ProgramError as exc:
                return self._error(exc.code, str(exc), details=getattr(exc, 'details', {}))
        with command_scope(self.app):
            result = self._read_model_context(include_source, check_edit_compatibility)
        embedded = (result.get('data') or {}).pop('_embedded_source', None) if isinstance(result, dict) else None
        if source_path is not None and result.get('success'):
            try:
                result['data'].update(write_source(result['data'], source_path, embedded))
            except ProgramError as exc:
                return self._error(exc.code, str(exc), details=exc.details)
        return result

    def model_revision(self, document_path=None, include_source=False, source_path=None, explain=False, parts=False):
        """get_model_context(detail="revision"): the document, its revision and counts.

        The summary reads the exact extents of every body twice (the body list and the revision); this reads the
        revision only, which a large part keeps cached while nothing changes. include_source and source_path give the
        program too, explain what the revision is made of and what changed since the last commit,
        parts every part file of an assembly with its own revision.
        """
        from .. import __version__
        from .shape_observation import document_revision
        started = time.perf_counter()
        if not self.is_connected:
            result = self.connect()
            if not result.get("success"):
                return result
        if document_path is not None:
            if not isinstance(document_path, str) or not Path(document_path).is_absolute():
                return self._error('INVALID_PATH', 'document_path must be an absolute saved part path')
            from .shape_observation import activate_target
            try:
                activate_target(self, document_path)
            except ProgramError as exc:
                return self._error(exc.code, str(exc), details=getattr(exc, 'details', {}))
        data = {'mcp_version': __version__, 'detail': 'revision', 'document': None}
        with command_scope(self.app):
            doc = self.app.ActiveDoc
            if doc is not None:
                path = self._get_doc_path(doc)
                data['document'] = {'title': self._get_doc_title(doc), 'path': path,
                                    'dirty': bool(com_get(doc, 'GetSaveFlag')), 'type': int(com_get(doc, 'GetType'))}
                source = None
                if data['document']['type'] == 1:
                    record = read_record(doc) if str(path).lower().endswith('.sldprt') else None
                    data['document_editable'] = record is not None
                    data['revision'] = observed_revision(doc, record) if record else document_revision(doc)
                    source = (record or {}).get('source')
                    if explain:
                        from .revision_state import explain as explained
                        from .shape_observation import content_state
                        from .shape_parametric import observed_state
                        data['explained'] = explained(path, observed_state(doc, record) if record else
                                                      content_state(doc))
                    data['feature_count'] = int(com_get(doc, 'GetFeatureCount', default=0) or 0)
                    data['body_count'] = len(list(typed(doc, 'IPartDoc').GetBodies2(0, False) or []))
                elif data['document']['type'] == 2:
                    # AS1: the revision of an assembly hashes its components, their placement and the state of
                    # their documents, and its mates.
                    from .assembly_reading import assembly_revision, assembly_state
                    state = assembly_state(self, doc)
                    # An assembly with a program record is edited by it.
                    data.update(assembly_editable(path))
                    data['revision'] = assembly_revision(self, doc, state)
                    data['feature_count'] = state['feature_count']
                    data['component_count'] = len(state['components'])
                    if explain:
                        from .assembly_identity import content
                        from .revision_state import explain as explained
                        data['explained'] = explained(path, content(path, state))
                    if parts:
                        from .assembly_parts_state import part_revisions
                        data['parts'] = part_revisions(self, doc)
                    if include_source or source_path:
                        from .assembly_program import read_assembly_record
                        source = (read_assembly_record(path) or {}).get('source')
                if source_path or include_source:
                    if source_path:
                        try:
                            data.update(write_source(data, source_path, source))
                        except ProgramError as exc:
                            return self._error(exc.code, str(exc), details=exc.details)
                    elif source:
                        data['source'] = source
        data['server_elapsed_ms'] = round((time.perf_counter() - started) * 1000, 3)
        return self._result(True, 'Document revision', data=data)

    def _read_model_context(self, include_source, check_edit_compatibility=False):
        doc = self.app.ActiveDoc
        from .. import __version__
        data = {"mcp_version": __version__, "shape_program_version": 3,
                "coordinate_system": API["coordinate_system"],
                "native_parameter_bindings": True, "in_place_edit": True,
                "workflow": "reconstruct_shape", "document": None}
        from ..build_info import server_state
        from .session_identity import solidworks_memory
        data['server'] = server_state()
        data['memory'] = solidworks_memory(self._sw_app)
        data['entry_points'] = ['execute_model_code','observe_model','inspect_model',
                                'model_api_lookup','measure_reference','export_model','expert_tools']
        data['constructors'] = [name.removeprefix('model.') for name in API['constructors']]
        data['defaults'] = {'observations': 'automatic after create/edit', 'checkpoint': 'automatic for edit',
                            'request_identity': 'automatic for shape mutations',
                            'reference_measurements': 'optional', 'delivery': 'explicit export_model'}
        if doc is not None:
            data["document"] = {"title": self._get_doc_title(doc),
                                "path": self._get_doc_path(doc)}
            data['document']['dirty'] = bool(com_get(doc,'GetSaveFlag'))
            data['document']['type'] = int(com_get(doc,'GetType'))
            if data['document']['type'] == 2:
                # An assembly has components and mates, no bodies.
                from .assembly_reading import assembly_context
                data['assembly'] = assembly_context(self, doc, full=True)
                data['revision'] = data['assembly']['revision']
                others = data['assembly'].pop('other_files', None)
                if others:
                    from .same_name import mixed_text
                    data.setdefault('warnings', []).append({
                        'code': 'COMPONENT_OTHER_FILE', 'documents': others[:12], 'action': mixed_text(others) +
                        '. Close the assembly without saving and the documents of the other folder, then open it again; '
                        'when it still shows them then, create with replace=true makes it anew'})
                data.update(assembly_editable(self._get_doc_path(doc)))
                # H-23: the program of an assembly is in its record (.shape.json), not in the document: include_source
                # and source_path give it (NATIVE_MAPPING_MISSING before).
                from .assembly_program import read_assembly_record
                try:
                    record = read_assembly_record(self._get_doc_path(doc)) if self._get_doc_path(doc) else None
                except Exception:
                    record = None
                if record and record.get('source'):
                    data['_embedded_source'] = record['source']
                    if include_source:
                        data['source'] = record['source']
                return self._result(True, "Assembly context", data=data)
            data["body_state"] = self._shape_body_state()
            if data['document']['type'] == 1:
                data.update(self._context_kernel_faults(doc))
            part = typed(doc, 'IPartDoc') if data['document']['type'] == 1 else None
            if part is not None:
                # Surface bodies (sheets of a shape program): hidden once the part has solids.
                sheets = part.GetBodies2(1, False) or []
                if sheets and isinstance(data['body_state'], dict):
                    data['body_state']['surface_bodies'] = [
                        {'name': str(com_get(b, 'Name')), 'visible': bool(com_get(b, 'Visible'))} for b in sheets]
            record = read_record(doc) if str(self._get_doc_path(doc)).lower().endswith('.sldprt') else None
            # Backward-compatible capability flag, not a compatibility certificate.
            data['document_editable'] = record is not None
            from ..program_include import changed_includes
            files = changed_includes(record)
            if files:
                # A shared file is newer than this part.
                data['includes_changed'] = files
                data.setdefault('warnings', []).append({
                    'code': 'INCLUDE_CHANGED', 'files': [item['file'] for item in files],
                    'missing': [item['file'] for item in files if item['change'] == 'missing'],
                    'action': "mode='edit' with parameters={} runs the program of this part with the files as they are now; "
                              'of a missing file the part keeps the text'})
            changed = stale_footprints(record)
            if changed:
                # A footprint source changed since this part was built.
                data['footprint_sources_changed'] = changed
                data.setdefault('warnings', []).append({
                    'code': 'FOOTPRINT_SOURCE_CHANGED', 'parts': [item['part'] for item in changed],
                    'action': 'an edit of this part (the same program) draws the pocket again from the changed part'})
            data['document_editable_meaning'] = 'embedded_program_available'
            if data['document']['type'] == 1:
                from .part_color import colour_facts
                colour = colour_facts(doc)
                if colour:
                    data['part_color'] = colour
            if record:
                if record['native'].get('placement_features'):
                    from .shape_placement import pending_placements
                    pending=pending_placements(doc,record['native']['placement_features'])
                    data['native_rebuild_state']={'status':'NATIVE_REBUILD_PENDING' if pending else 'READY','pending':pending}
                data.update(revision=observed_revision(doc,record),
                            parameters=global_values(doc,record),
                            components=self._public_shape_native(record['native'])['components'],model_id=record['model_id'],
                            document_edit_scope='dependency_reconcile' if record['native'].get('ownership') else 'same_topology')
                from .shape_edit_compatibility import edit_compatibility
                data['edit_compatibility'] = edit_compatibility(self, doc, record, check_edit_compatibility)
                data['source_sha256'] = source_sha256(record.get('source'))
                data['_embedded_source'] = record.get('source')
                if include_source:
                    data['source']=record['source']
                    data['source_parameters']=record['program']['parameters']
            elif str(self._get_doc_path(doc)).lower().endswith('.sldprt'):
                from .shape_observation import document_revision
                data['revision'] = document_revision(doc)
        return self._result(True, "Shape modeling context", data=data)

    def measure_reference(self, image_path, queries, projection='unknown', calibration=None,
                          background=None, threshold=32, annotation_directory=None):
        from ..reference_measure import measure_reference
        try:
            data = measure_reference(image_path, queries, projection, calibration,
                                     background, threshold, annotation_directory)
            return self._result(True, 'Read-only reference measurements', data=data)
        except Exception as exc:
            # A query the tool cannot answer is fixed by changing the query.
            return self._error(getattr(exc, 'code', 'REFERENCE_MEASUREMENT_FAILED'), str(exc),
                               stage='reference_query', details=getattr(exc, 'details', {}) or None,
                               fix='code' if isinstance(exc, ProgramError) else None)

    def _context_kernel_faults(self, doc):
        """The kernel faults of every solid body (IBody2.Check3) in get_model_context, so a body
        the kernel rejects shows before a Boolean with it fails. Two "bad loops" lived in a car body for days while
        feature_health answered healthy. Additive fields: kernel_faults [{body, count, codes}] (only faulty bodies)
        and kernel_check {checked_bodies, elapsed_ms, unreadable_bodies}: a body whose Check3 cannot be read is listed
        there and not counted as checked; null with kernel_check.error when the check fails as a whole."""
        from .com_lists import every_solid_body
        from .model_inspection import kernel_fault_brief
        started = time.perf_counter()
        unreadable = []
        try:
            found = kernel_fault_brief(self, doc, unreadable=unreadable)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            return {'kernel_faults': None, 'kernel_check': {'error': f'{type(exc).__name__}: {exc}'[:200]}}
        checked = len(every_solid_body(self, doc)) - len(unreadable)
        result = {'kernel_faults': found,
                  'kernel_check': {'checked_bodies': checked,
                                   'elapsed_ms': round((time.perf_counter() - started) * 1000, 1),
                                   **({'unreadable_bodies': unreadable[:32]} if unreadable else {})}}
        if found:
            result['kernel_check']['repair'] = KERNEL_REPAIR
        return result

    def _shape_body_state(self, names=None):
        """Body list with exact extents (robust_bbox); GetBodyBox alone overstates them.

        extent_disagreements lists the sides where IBody2.GetExtremePoint missed an extreme that the
        tessellation of the body shows; the boxes already carry the corrected values. names limits
        the list to those bodies (validation="fast" after an edit).
        """
        state = dict(self.list_bodies(include_hidden=True, unit="mm").get("data", {}))
        if names is not None:
            state['bodies'] = [item for item in state.get('bodies') or [] if item.get('name') in names]
            state['body_scope'] = 'changed_bodies'
        items = state.get('bodies') or []
        if names is not None and not items:
            return state
        try:
            if not items or len(items) > 64:
                raise ValueError('Exact extents are read for 1-64 bodies')
            from .model_inspection import body_extents, overall_method
            doc = self.app.ActiveDoc
            by_name = {str(com_get(b, 'Name')): b for b in self._get_solid_bodies(doc, True)}
            extents = body_extents(self, doc, {item['name']: by_name[item['name']] for item in items})
            missing = [item['name'] for item in items if item['name'] not in extents]
            if missing:
                raise ValueError('No exact extents for ' + ', '.join(missing))
            state['bodies'] = [{**item, 'bbox': {k: [round(v, 4) for v in extents[item['name']][0][k]]
                                                 for k in ('min', 'max')}} for item in items]
            reports = [extents[item['name']][1] for item in items]
            state['bbox_method'] = overall_method(reports)
            uncertainty = [r['uncertainty_mm'] for r in reports if r.get('uncertainty_mm') is not None]
            if uncertainty:
                state['bbox_uncertainty_mm'] = max(uncertainty)
            disagreements = [{'body': item['name'], **d} for item, r in zip(items, reports)
                             for d in r.get('disagreements') or []]
            if disagreements:
                state['extent_disagreements'] = disagreements
        except Exception:
            # Never present an approximate box with more digits than it deserves.
            state['bodies'] = [{**item, 'bbox': ({k: [round(v, 1) for v in item['bbox'][k]] for k in ('min', 'max')}
                                                 if item.get('bbox') else None)} for item in items]
            state['bbox_method'] = 'approximate_GetBodyBox'
        return state

    def observe_model(self, directory=None, document_path=None, expected_revision=None,
                      components=None, views=None, width=1000, sections=None, flat=False, overwrite=False,
                      cameras=None, fit='model', color_by='none', highlight=None, bodies=None, display='current',
                      hide=None, opaque=None, explode=None, section=None, labels=None, pose=None, compare_with=None):
        from .shape_observation import observe
        try:
            if directory is None:
                if not document_path or not Path(document_path).is_absolute():
                    raise ProgramError('OBSERVATION_TARGET_REQUIRED','Use absolute document_path')
                directory = str(Path(document_path).parent/'.solidworks-mcp-observations')
            if fit not in {'model', 'content'} or color_by not in {'none', 'body'}:
                raise ProgramError('INVALID_ARGUMENT', "fit is model or content; color_by is none or body")
            if highlight is not None and (not isinstance(highlight, list) or
                                          not all(isinstance(h, str) and h for h in highlight)):
                raise ProgramError('INVALID_ARGUMENT', 'highlight is a list of component names')
            # A picture is of the model as it is now, unless the caller holds a revision.
            expected_revision = expected_revision or 'current'
            is_assembly = str(document_path or '').lower().endswith('.sldasm')
            arranged = any((hide, opaque, explode, section, labels, pose))
            arrange = None
            if arranged or (is_assembly and highlight):
                # Components hidden, moved, cut and named in the pictures only.
                from .arranged_view import arrangement
                arrange = arrangement(hide, opaque, explode, section, labels, pose, highlight if is_assembly else None)
            chosen = views
            if cameras:
                # views=[] beside cameras means the cameras alone (it was refused).
                chosen = list(views or []) + list(cameras)
            elif views is not None and not views:
                raise ProgramError('INVALID_VIEWS', 'views is empty and no cameras are given: pass standard views, '
                                                    'cameras, or neither for front, right and isometric')
            if isinstance(chosen, list) and len(chosen) > 6:
                raise ProgramError('INVALID_VIEWS', f'views and cameras together are at most 6 ({len(chosen)} given)')
            # The labels stand beside the picture: it is cropped before they are written.
            before_labels = {'crop': crop_to_content} if arrange and fit == 'content' else {}
            if compare_with:
                others = {'components': components, 'bodies': bodies, 'sections': sections, 'hide': hide, 'opaque': opaque,
                          'explode': explode, 'section': section, 'labels': labels, 'pose': pose, 'highlight': highlight,
                          'color_by': color_by != 'none'}
                return self._result(True, 'Two models with one camera', data=self._compared_views(
                    directory, document_path, expected_revision, compare_with, chosen, width, display, flat, overwrite,
                    [name for name, value in others.items() if value], fit == 'content'))
            data = observe(self, directory, document_path, expected_revision, components, chosen, width,
                           sections, flat, overwrite, bodies, display,
                           **({'arrange': arrange, **before_labels} if arrange else {}))
            if fit == 'content' and not before_labels:
                for frame in data.get('images') or []:
                    crop_to_content(frame)
            if is_assembly and (color_by == 'body' or highlight):
                from .arranged_view import drawn_views
                data['images'] = list(data.get('images') or []) + drawn_views(
                    self, self.app.ActiveDoc, arrange or {}, document_path, chosen, width, color_by == 'body',
                    data.get('directory') or directory)
            elif color_by == 'body' or highlight:
                data['images'] = list(data.get('images') or []) + self._colored_views(
                    data, document_path, chosen, width, color_by == 'body', highlight or [])
            return self._result(True, 'Revision-checked native model observation', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'OBSERVATION_FAILED'), str(exc),
                               details=getattr(exc, 'details', {}), fix=getattr(exc, 'fix', None))

    def _compared_views(self, directory, document_path, expected_revision, compare_with, views, width, display, flat,
                        overwrite, more, crop=False):
        """The document beside another one, a kept state of it or a program, both framed as one. more: names
        of the options given that arrange one model."""
        from .compared_view import compared
        from .shape_observation import observe
        if more:
            raise ProgramError('INVALID_ARGUMENT', f"compare_with does not go with {', '.join(more)}: they arrange one "
                               'model. It takes views, cameras, width, fit, display, flat and overwrite',
                               argument='compare_with', unsupported=more)

        def observe_one(path, box, folder, main):
            return observe(self, folder, path, expected_revision if main else 'current', None, views, width, None,
                           flat, overwrite if main else True, None, display, frame_box=box)
        data, images, other = compared(self, observe_one, document_path, compare_with, views, width, directory,
                                       **({'crop': content_rectangle} if crop else {}))
        return {**data, 'images': images, 'compared': other}

    def _colored_views(self, data, document_path, views, width, by_body, highlight):
        """Images rendered from the tessellation: one colour per body, or the faces of components tinted.

        Nothing in the part changes: colours exist only in these images. Views follow the
        native ones (standard names and custom cameras).
        """
        from ..reference_probe import PALETTE, VIEW_DIRECTIONS, render_colored
        from .native_mesh import document_meshes, mesh_cache_key
        from .shape_observation import normalize_views
        from .shape_parametric import feature_owners, read_record
        import numpy as np
        doc = self.app.ActiveDoc
        record = read_record(doc)
        with read_scope(self):
            meshes = document_meshes(self, doc, detail=True, cache_key=mesh_cache_key(doc, data.get('revision')))
            owners = {}
            if highlight:
                mapping = feature_owners(((record or {}).get('native') or {}).get('ownership'))
                for body in self._get_solid_bodies(doc):
                    name = str(com_get(body, 'Name'))
                    if name not in meshes:
                        continue    # a hidden body is not drawn
                    from .com_lists import body_faces
                    for index, face in enumerate(body_faces(body, ('GetFeature',), typed)):
                        try:
                            feature = com_get(face, 'GetFeature')
                            label = str(com_get(feature, 'Name')) if feature is not None else None
                        except Exception:
                            label = None
                        if label:
                            owners[(name, index)] = mapping.get(label, label)
        names = sorted(meshes)
        triangles, colors, labels = [], [], []
        wanted = set(highlight)
        components = (record or {}).get('native', {}).get('components') or {}
        # A highlighted component that was consumed shows through the components that hold it.
        chain = {}
        for name, item in components.items():
            owner, seen = name, set()
            while components.get(owner, {}).get('consumed_by') and owner not in seen:
                seen.add(owner)
                owner = components[owner]['consumed_by']
                chain.setdefault(name, []).append(owner)
        found = set()
        for index, name in enumerate(names):
            mesh = meshes[name]
            base = np.array(PALETTE[index % len(PALETTE)] if by_body else (200, 200, 205), float)
            color = np.tile(base, (len(mesh['triangles']), 1))
            if wanted:
                for face_index in np.unique(mesh['faces']):
                    owner = owners.get((name, int(face_index)))
                    if owner in wanted:
                        found.add(owner)
                        color[mesh['faces'] == face_index] = HIGHLIGHT_RGB
            triangles.append(mesh['triangles'])
            colors.append(color)
            if by_body:
                labels.append((name, PALETTE[index % len(PALETTE)]))
        if wanted:
            labels.append(('highlight: ' + ', '.join(sorted(wanted)), HIGHLIGHT_RGB))
        triangles, colors = np.vstack(triangles), np.vstack(colors)
        target = Path(data.get('directory') or Path(document_path).parent)
        images = []
        for spec in normalize_views(views):
            direction, up = (spec['direction'], spec['up']) if 'direction' in spec else VIEW_DIRECTIONS[spec['name']]
            image = render_colored(triangles, colors, direction, up, spec.get('width', width), labels[:24])
            kind = 'bodies' if by_body else 'highlight'
            path = target / f"{kind}_{spec['name']}.png"
            image.save(path)
            images.append({'view': f"{kind}_{spec['name']}", 'path': str(path), 'kind': f'tessellation_{kind}',
                           'legend': 'rendered from the tessellation; colours exist only in this image'})
        missing = sorted(wanted - found)
        if missing:
            data['highlight_not_found'] = missing
            data['highlight_note'] = ('faces are matched by the feature that made them; a component whose faces were '
                                      'all replaced by a later feature (fillet, Boolean) has none of its own: '
                                      + ', '.join(f'{m} -> {chain.get(m, [m])[-1]}' for m in missing if m in chain))
        return images

    def inspect_model(self, document_path, expected_revision, components=None, sections=None, precision='summary',
                      body_pairs=None, printability=None, interference=None, insertion=None, motion=None,
                      smoothness=None, checks=None):
        from .model_inspection import inspect_model
        try:
            data = inspect_model(self,document_path,expected_revision,components,sections,precision,body_pairs,
                                 printability,interference,insertion,motion,smoothness,
                                 **({'checks': checks} if checks is not None else {}))
            from .graphics_mesh import inspection_message
            return self._result(True, inspection_message(data), data=data)
        except Exception as exc:
            return self._error(getattr(exc,'code','INSPECTION_FAILED'),str(exc),details=getattr(exc,'details',{}),
                               fix=getattr(exc,'fix',None))

    def export_model(self, document_path, expected_revision, directory, expected_bodies=None, deviation_mm=.02,
                     mesh_cleanup='none', diagnostics_directory=None, replace=False, appearance=False, max_bodies=64,
                     print=True, print_settings=None, step=True):
        # print: the print files; the name shadows the builtin here only.
        from .model_delivery import export_model
        try:
            return self._result(True,'Validated files published',data=export_model(
                self,document_path,expected_revision,directory,expected_bodies,deviation_mm,mesh_cleanup,
                diagnostics_directory,replace,appearance,max_bodies,
                False if print is False else (print_settings if print_settings is not None else True),
                step is not False))
        except Exception as exc:
            details = getattr(exc,'details',{})
            return self._error(getattr(exc,'code','EXPORT_FAILED'),str(exc),details=details,
                               stage=details.get('stage','export'),
                               com_hresult=details.get('com_hresult',getattr(exc,'hresult',None)))

    def compare_mesh(self, document_path, reference_mesh=None, expected_revision=None, transform=None, align='none',
                     tolerance_mm=.3, bodies=None, exclude=None, views=None, directory=None,
                     sample_spacing_mm=None, max_clusters=None, include=None, visible_only=False,
                     ignore_interfaces=False, metrics=None, normal_threshold_deg=8., crease_angle_deg=25.,
                     crease_step_mm=None, accept=None, sections=None, baseline=None, feature_images=None,
                     documents=None, reference_meshes=None, ignore_inside=False, clusters='significant'):
        """Deviation of the built bodies from a reference 3D mesh, both ways, in clusters.

        Beyond distances: surface orientation, crease lines and sub-tolerance offsets (findings),
        accepted zones and the change against an earlier run (baseline).
        """
        from .mesh_reference import compare_mesh
        try:
            data = compare_mesh(self, document_path, reference_mesh, expected_revision, transform, align,
                                tolerance_mm, bodies, exclude, views, directory, sample_spacing_mm, max_clusters,
                                include, visible_only, ignore_interfaces, metrics, normal_threshold_deg,
                                crease_angle_deg, crease_step_mm, accept, sections, baseline, feature_images,
                                documents, reference_meshes, ignore_inside, clusters)
            return self._result(True, 'Built bodies compared with the reference mesh', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'MESH_COMPARISON_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)})

    def probe_reference(self, reference_mesh, mode, transform=None, zone=None, views=None, cameras=None, size=900,
                        sections=None, direction=None, step_mm=None, points=None, threshold_mm=None,
                        crease_angle_deg=25., max_lines=20, fit=None, inlier_mm=None, limit=30, axes=None,
                        directory=None, image=None, document_path=None, expected_revision=None, bodies=None,
                        meshes=None, frame=None, box=None, base='plane', section=False, fit_size_mm=None):
        """Numbers and images of the reference mesh itself; the model beside it only for render."""
        from ..reference_probe import probe_reference
        try:
            model = revision = None
            hidden = {}
            if document_path is not None:
                if mode != 'render':
                    raise ProgramError('INVALID_ARGUMENT', 'document_path (the model beside the reference) applies '
                                                           'to mode=render only')
                from .mesh_reference import _target, capture, hidden_note
                doc, record, revision = _target(self, document_path, expected_revision)
                captured = capture(self, doc, revision, bodies)
                model, hidden = captured['triangles'], hidden_note(captured)
                if directory is None:
                    directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
            data = probe_reference(reference_mesh, mode, transform=transform, zone=zone, views=views, cameras=cameras,
                                   size=size, sections=sections, direction=direction, step_mm=step_mm, points=points,
                                   threshold_mm=threshold_mm, crease_angle_deg=crease_angle_deg, max_lines=max_lines,
                                   fit=fit, inlier_mm=inlier_mm, limit=limit, axes=axes, directory=directory,
                                   image=image, model_triangles=model, meshes=meshes, frame=frame, box=box, base=base,
                                   section=section, fit_size_mm=fit_size_mm)
            if document_path is not None:
                data.update(document_path=document_path, revision=revision, **hidden)
            return self._result(True, 'Reference mesh probed', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'PROBE_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)})

    def section_reference(self, document_path, reference_mesh, plane, expected_revision=None, transform=None,
                          bodies=None, directory=None, zone=None):
        """One plane section of the built bodies and of the reference mesh, in common coordinates."""
        from .mesh_reference import section_reference
        try:
            data = section_reference(self, document_path, reference_mesh, plane, expected_revision, transform,
                                     bodies, directory, zone)
            return self._result(True, 'Section of the built bodies and the reference mesh', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'SECTION_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)})

    def probe_model(self, mode, document_path=None, expected_revision=None, source='native', code=None,
                    parameters=None, rays=None, hits='first', frame=None, box=None, step_mm=None, points=None,
                    threshold_mm=None, plane=None, reference_mesh=None, transform=None, tolerance_mm=None,
                    bodies=None, image=True, directory=None, base='plane', code_path=None, precision='exact'):
        """Measure the built part, or its draft, in a frame of your own (S8): rays, height maps, sections and a
        difference map against a reference mesh. Read-only."""
        from .model_probe import probe_model
        try:
            code = program_text(code, code_path)
            program = None
            chosen = None
            if source == 'draft' and mode == 'rays' and code is None and document_path is not None:
                # Rays are native only; a client that filled in source
                # 'draft' for them meant the built part of document_path.
                source, chosen = 'native', "native: mode=rays casts rays on the built part"
            if source == 'draft':
                if (code is None) == (document_path is None):
                    raise ProgramError('INVALID_ARGUMENT',
                                       "source='draft' takes code, code_path or document_path (the program of the "
                                       'saved part)')
                if code is not None:
                    program = run_program(code, parameters)
                else:
                    record = self._sidecar_record(Path(document_path))
                    current = {k: v['value'] for k, v in record['program']['parameters'].items()}
                    _, program, _ = edited_program(record, None, None, parameters, lambda: current)
            elif code is not None or parameters:
                raise ProgramError('INVALID_ARGUMENT', "code, code_path and parameters apply to source='draft'")
            data = probe_model(self, mode, document_path, expected_revision, source, program, rays, hits, frame,
                               box, step_mm, points, threshold_mm, plane, reference_mesh, transform, tolerance_mm,
                               bodies, image, directory, base, precision)
            if program is not None:
                data['parameters'] = {k: v['value'] for k, v in program['parameters'].items()}
            if chosen:
                data['source_chosen'] = chosen
            return self._result(True, 'Model probed', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'PROBE_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)},
                               fix=getattr(exc, 'fix', None))

    def _draft(self, program, views=None, components=None, directory=None, warnings=None):
        """COM-free predicted extents and optional silhouette images of a compiled program.

        warnings, a list, receives the program warnings, computed on the same draft, and the
        warnings of the draft itself (NEAR_COINCIDENT_CUT).
        """
        from ..shape_draft import (VIEWS, draft_components, draft_extents, component_extents,
                                   render_view)
        if views is not None and (not isinstance(views, list) or not 1 <= len(views) <= 6 or
                                  len(set(views)) != len(views) or any(v not in VIEWS for v in views)):
            raise ProgramError('INVALID_VIEWS', 'draft_views is a list of unique views: ' + ', '.join(VIEWS))
        try:
            drafted = draft_components(program)
            draft = draft_extents(program, drafted)
        except ProgramError:
            raise
        except Exception as exc:
            if views or components:
                raise
            if warnings is not None:
                warnings.extend(program_warnings(program))
            # Extents are advisory: a draft defect must never fail a valid program.
            return {'unavailable': f'{type(exc).__name__}: {exc}'}, []
        # How many faces every body will have.
        from ..face_count import foretold
        counts = foretold(program, drafted)
        if counts:
            draft['predicted_faces'] = counts
        if warnings is not None:
            warnings.extend(program_warnings(program, drafted))
            warnings.extend(skin_warnings(program, drafted))
        if components:
            draft['components'] = component_extents(program, components, drafted)
        images = []
        if views:
            if directory is None:
                from .runtime import default_state_dir
                directory = default_state_dir() / 'drafts' / uuid.uuid4().hex
            elif not Path(directory).is_absolute():
                raise ProgramError('INVALID_PATH', 'draft_directory must be absolute')
            images = [render_view(drafted, view, Path(directory) / f'draft_{view}.png') for view in views]
        return draft, images

    def compare_reference(self, image_path=None, view='front', code=None, parameters=None, document_path=None,
                          height_mm=None, levels=24, tolerance_mm=1.5, align='bbox', background=None,
                          threshold=32, directory=None, source='draft', transform=None, reference_mesh=None,
                          documents=None, code_path=None):
        """Compare the silhouette of a program or a saved part with a reference image or mesh.

        source='draft' predicts the silhouette from the program without COM;
        source='native' tessellates the bodies of the open saved part. A reference mesh
        (.stl/.obj/...) is rendered in the view by the server, in model coordinates after
        transform, so no alignment or height is needed.
        """
        from ..reference_compare import compare_reference
        from ..shape_draft import draft_components
        try:
            # The mesh by the name compare_mesh and probe_model use.
            if reference_mesh is not None:
                if image_path not in (None, reference_mesh):
                    raise ProgramError('INVALID_ARGUMENT', 'Pass the reference once: image_path or reference_mesh')
                image_path = reference_mesh
            if not image_path:
                raise ProgramError('INVALID_ARGUMENT', 'image_path (an image or a mesh) or reference_mesh is required')
            if source not in {'draft', 'native'}:
                raise ProgramError('INVALID_ARGUMENT', "source is 'draft' or 'native'")
            code = program_text(code, code_path)
            if (code is None) == (document_path is None):
                raise ProgramError('INVALID_ARGUMENT', 'Pass either code (or code_path) or document_path')
            frames = None
            from ..mesh_compare import is_mesh_path
            if is_mesh_path(image_path):
                image_path, frames = self._mesh_reference_image(image_path, view, transform, directory,
                                                                document_path)
            elif transform is not None:
                raise ProgramError('INVALID_ARGUMENT', 'transform applies to a reference mesh only')
            if documents is not None and source != 'native':
                raise ProgramError('INVALID_ARGUMENT', "documents compares built parts: source='native'")
            if source == 'native':
                return self._compare_native(image_path, view, document_path, parameters, height_mm, levels,
                                            tolerance_mm, align, background, threshold, directory, frames,
                                            documents)
            if code is not None:
                program = run_program(code, parameters)
            else:
                record = self._sidecar_record(Path(document_path))
                current = {k: v['value'] for k, v in record['program']['parameters'].items()}
                _, program, _ = edited_program(record, None, None, parameters, lambda: current)
                if directory is None:
                    directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
            if directory is None:
                from .runtime import default_state_dir
                directory = str(default_state_dir() / 'compare')
            data = compare_reference(image_path, draft_components(program), view, height_mm, levels,
                                     tolerance_mm, align, background, threshold, directory, frames)
            data['parameters'] = {k: v['value'] for k, v in program['parameters'].items()}
            return self._result(True, 'Draft silhouette compared with the reference', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'REFERENCE_COMPARISON_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)},
                               fix=getattr(exc, 'fix', None))

    @staticmethod
    def _mesh_reference_image(mesh_path, view, transform, directory, document_path):
        """Render a reference mesh silhouette in the view and its opposite: (image path, frames)."""
        from ..mesh_compare import load_reference, render_silhouette
        from ..reference_compare import OPPOSITE
        triangles, _ = load_reference(mesh_path, transform)
        if directory is None:
            if document_path:
                directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
            else:
                from .runtime import default_state_dir
                directory = str(default_state_dir() / 'compare')
        target = Path(directory)
        if not target.is_absolute():
            raise ProgramError('INVALID_PATH', 'directory must be absolute')
        stem = Path(mesh_path).stem
        path = target / f'reference_{stem}_{view}.png'
        frames = {view: render_silhouette(triangles, view, path)}
        # The opposite view gets its own frame, so the check for a reference drawn from the
        # other side stays exact as well.
        frames[OPPOSITE[view]] = render_silhouette(triangles, OPPOSITE[view],
                                                   target / f'reference_{stem}_{OPPOSITE[view]}.png')
        return str(path), frames

    def _compare_native(self, image_path, view, document_path, parameters, height_mm, levels, tolerance_mm,
                        align, background, threshold, directory, frames=None, documents=None):
        """Silhouette of the bodies as built: cuts, patches and anchored features included. An assembly gives the
        visible bodies of its components in its coordinates, documents=[...] adds parts in the same coordinate
        system."""
        from ..mesh_checks import MeshSilhouette
        from ..reference_compare import compare_reference
        from .mesh_reference import compared_model
        import numpy as np
        if document_path is None or parameters:
            raise ProgramError('INVALID_ARGUMENT',
                "source='native' compares the saved part at document_path as built; parameters are not applied")
        if not Path(document_path).is_absolute():
            raise ProgramError('INVALID_PATH', 'document_path must be absolute')
        doc, record, revision, model, scope = compared_model(self, document_path, None, None, documents)
        activated = bool(getattr(self, '_target_activated', False))
        hidden = model.get('hidden') or []
        meshes = {name: model['triangles'][model['body'] == index] for index, name in enumerate(model['bodies'])}
        if directory is None:
            directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
        data = compare_reference(image_path, MeshSilhouette(np.vstack(list(meshes.values()))), view, height_mm,
                                 levels, tolerance_mm, align, background, threshold, directory, frames)
        data.update(document_path=document_path, revision=revision,
                    bodies=list(meshes), triangles=int(sum(len(m) for m in meshes.values())),
                    **({'model_scope': scope} if scope['kind'] != 'part' else {}),
                    **({'hidden_bodies_left_out': hidden} if hidden else {}),
                    **({'activated': activated} if activated else {}))
        return self._result(True, 'Native silhouette compared with the reference', data=data)

    @staticmethod
    def _sidecar_record(path):
        """The record written by the last commit, verified against the saved part; no COM."""
        if not path.is_absolute():
            raise ProgramError('INVALID_PATH', 'document_path must be absolute')
        sidecar = path.with_suffix('.shape.json')
        try:
            record = json.loads(sidecar.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise ProgramError('PLAN_SOURCE_UNAVAILABLE',
                'No readable .shape.json beside the part; the plan is reported by the edit itself') from exc
        if not path.is_file() or record.get('native_file_sha256') != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ProgramError('PLAN_SOURCE_STALE',
                'The .shape.json sidecar does not describe the saved part; the plan is reported by the edit itself')
        return record

    def _plan_shape_edit(self, code, parameters, document_path, patch, draft_views=None,
                         draft_components=None, draft_directory=None, accept_warnings=None, code_path=None):
        """COM-free preview of an edit from the sidecar written by the last commit.

        With code or code_path the answer also says how the program differs from the embedded one:
        changed lines (a short unified diff) and changed components.
        """
        path = Path(document_path)
        record = self._sidecar_record(path)
        current = {k: v['value'] for k, v in record['program']['parameters'].items()}
        new_code, program, changed = edited_program(record, code, patch, parameters, lambda: current)
        reconcile, _, _ = prepare_reconcile(record, program)
        if program.get('folders'):
            # A folder name a feature of the part has is refused before the build.
            from .tree_edits import refuse_folder_conflicts
            refuse_folder_conflicts(record['program'], program, record['native'].get('feature_inventory'),
                                    record['native'].get('ownership'), reconcile.get('deleted') or ())
        from ..record_codec import forecast, nearly_full
        use = forecast(program, new_code, before=record)
        warnings = [item for item in (nearly_full(use),) if item]
        draft, images = self._draft(program, draft_views, draft_components, draft_directory, warnings)
        from ..part_weight import planned
        weight, jumped = planned(program, draft, record.get('native') or {})
        warnings.extend(jumped)
        warnings, accepted = finalize_warnings(warnings, program, accept_warnings, record.get('warning_ids'))
        from ..program_include import told
        data = {'status': 'PROGRAM_VALIDATED', **told(program), **component_budget(program), 'record': use,
                'document': str(path), 'plan': edit_plan(reconcile), **weight,
                'changed_source_lines': changed, 'patch_applied': patch is not None,
                'source_sha256': source_sha256(new_code),
                'embedded_source_sha256': source_sha256(record.get('source')),
                'draft': draft, 'images': images, 'warnings': warnings,
                # H-14: the values the draft was computed at, for the parameters the call set.
                **({'parameters_applied': {name: program['parameters'][name]['value'] for name in parameters
                                           if name in program['parameters']}} if parameters else {}),
                **({'accepted_warnings': accepted} if accepted else {}),
                **({'code_path': code_path} if code_path else {})}
        if code is not None or patch is not None or program.get('includes'):
            from .shape_working_view import changed_components
            if code is not None or patch is not None:
                data['source_diff'] = source_diff(record.get('source'), new_code)
            data['changed_components'] = changed_components(record['program'], program)
        return self._result(True, 'Edit plan computed without CAD mutation', data=data)

    def execute_model_code(self, code=None, mode="analyze", output_path=None,
                           parameters=None, observe=True, document_path=None,
                           expected_revision=None, patch=None, draft_views=None,
                           draft_components=None, draft_directory=None, code_path=None,
                           accept_warnings=None, components=None, observe_views=None, observe_cameras=None,
                           validation='auto', checks_budget_sec=None, replace=False, resume=False, to=None,
                           part_programs=None, poses=None):
        started = time.monotonic()
        committed_document = None
        program = None
        execution = {'native_mutation_started':False, 'source_preserved':None, 'phase':'preflight'}
        if observe_views is not None or observe_cameras is not None:
            # Chosen views replace the default three; observe=false still turns views off.
            chosen = list(observe_views or []) + list(observe_cameras or [])
            observe = chosen if observe is not False and chosen else observe
        if validation not in {'auto', 'full', 'fast'}:
            return self._error('INVALID_ARGUMENT', 'validation is auto, full or fast')
        try:
            if code_path is not None:
                if code is not None or patch is not None:
                    raise ProgramError('INVALID_ARGUMENT', 'code_path replaces code: pass one of code, code_path or patch')
                code = read_code_path(code_path)
            if patch is not None and code is not None:
                raise ProgramError('INVALID_ARGUMENT', 'Use either code or patch, not both')
            if patch is not None and not (mode in {'edit', 'preview'} or (mode == 'analyze' and document_path)):
                raise ProgramError('INVALID_ARGUMENT',
                    'patch edits the embedded program: use mode=edit, or analyze with document_path')
            if document_path is None and mode in {'analyze', 'create'} and not str(code or '').strip():
                # A client that drops an argument it does not know (source_path) sends no program at all.
                raise ProgramError('EMPTY_PROGRAM', 'There is no program: pass code, or code_path=<absolute path of the '
                                   'program file>; with document_path the program of that document is taken',
                                   arguments=['code', 'code_path', 'document_path'])
            from ..shape_warnings import validate_accept
            validate_accept(accept_warnings)
            from .assembly_program import is_assembly_request
            # Replace rebuilds a part a shape program made.
            if not isinstance(replace, bool) or (replace and mode != 'create'):
                raise ProgramError('INVALID_ARGUMENT', 'replace=true is for mode=create over a part or an assembly a '
                                   'program made', argument='replace')
            if to is not None and mode != 'revert':
                raise ProgramError('INVALID_ARGUMENT', 'to names the kept state that mode=revert puts back',
                                   argument='to')
            # Resume goes on from the kept build of a create that failed.
            if not isinstance(resume, bool) or (resume and (mode != 'create' or
                                                           is_assembly_request(code, output_path, document_path))):
                raise ProgramError('INVALID_ARGUMENT', 'resume=true is for mode=create of a part whose last create '
                                   'failed', argument='resume')
            if is_assembly_request(code, output_path, document_path):
                # An assembly program (assembly(name), asm.part, asm.check).
                if components is not None or draft_views:
                    raise ProgramError('INVALID_ARGUMENT', 'An assembly program takes code (or patch), mode, '
                                       'output_path, document_path, expected_revision and parameters')
                from .assembly_build import execute_assembly_program
                from .graphics_mesh import unmeasured_words
                # AS6: parameters set the asm.parameter values, as they set model.parameter in a shape program.
                chosen = {key: value for key, value in (('replace', replace or None), ('to', to), ('poses', poses),
                                                         ('part_programs', part_programs), ('code_path', code_path))
                          if value is not None}
                # The service says when its native work begins (assembly_build.begins).
                self._assembly_execution = execution
                try:
                    data = execute_assembly_program(self, code, mode, output_path, document_path, expected_revision,
                                                    patch, parameters, checks_budget_sec, **chosen)
                finally:
                    self._assembly_execution = None
                passed = data.get('checks_passed', True)
                return self._result(True, {'PROGRAM_VALIDATED': 'Assembly program validated without CAD mutation',
                                           'NATIVE_GEOMETRY_CREATED': 'Assembly created',
                                           'NATIVE_GEOMETRY_UPDATED': 'Assembly updated',
                                           'NATIVE_GEOMETRY_REVERTED': 'Assembly reverted'}[data['status']] +
                                    ('' if passed else '; checks failed: ' + ', '.join(
                                        item['kind'] for item in data.get('checks') or []
                                        if item.get('passed') is False)) +
                                    unmeasured_words(data.get('unmeasured_components')), data=data)
            if part_programs is not None or poses is not None:
                raise ProgramError('INVALID_ARGUMENT', 'part_programs and poses try new parts in a built assembly: '
                                   'mode=analyze with document_path of its .SLDASM', argument='part_programs')
            if checks_budget_sec is not None:
                # The budget is of the checks of an assembly program.
                raise ProgramError('INVALID_ARGUMENT', 'checks_budget_sec is for an assembly program (create or edit)',
                                   argument='checks_budget_sec')
            if components is not None and mode != 'preview':
                raise ProgramError('INVALID_ARGUMENT', 'components selects what mode=preview builds')
            if mode == 'revert':
                if code is not None or patch is not None or parameters or output_path:
                    raise ProgramError('INVALID_ARGUMENT', 'revert takes only document_path, expected_revision and to')
                return self._revert_shape_program(document_path, expected_revision, observe, execution, to)
            if mode == 'edit':
                if output_path:
                    raise ProgramError('INVALID_ARGUMENT','edit uses document_path, not output_path')
                result = self._edit_shape_program(code,parameters,document_path,expected_revision,observe,
                                                  execution,patch=patch,accept_warnings=accept_warnings,
                                                  validation=validation)
                if code_path and isinstance(result.get('data'), dict) and result.get('success'):
                    result['data']['code_path'] = code_path
                return result
            if mode == 'preview':
                from .shape_preview import preview_program
                return self._result(True, 'Components built in a temporary part; nothing was saved',
                                    data=preview_program(self, code, parameters, document_path, patch, components,
                                                         accept_warnings, code_path))
            if mode not in {"analyze", "create"}:
                raise ProgramError("INVALID_MODE", "Use analyze, create, edit, revert or preview")
            if mode != 'analyze' and (draft_views or draft_components or draft_directory):
                raise ProgramError('INVALID_ARGUMENT', 'draft_* options belong to mode=analyze')
            if mode == 'analyze' and document_path:
                return self._plan_shape_edit(code, parameters, document_path, patch, draft_views,
                                             draft_components, draft_directory, accept_warnings, code_path)
            timer = PhaseTimer(self._runtime.record_progress) if mode == 'create' else None
            phase(timer, 'preflight')
            program = run_program(code, parameters)
            specs = plan_recipes(program,{k:f'D{i+1}@ShapeParameters' for i,k in enumerate(program['parameters'])})
            from ..record_codec import forecast, nearly_full, refuse_oversized
            if mode == "analyze":
                # How much of its room the record of the part will take.
                use = forecast(program, code, specs)
                from ..curve_costs import curves_warning
                warnings = [item for item in (nearly_full(use), curves_warning(specs)) if item]
                draft, images = self._draft(program, draft_views, draft_components, draft_directory, warnings)
                warnings, accepted = finalize_warnings(warnings, program, accept_warnings)
                from ..program_include import told
                return self._result(True, "Shape program compiled without CAD mutation",
                                    data={"status": "PROGRAM_VALIDATED", **told(program), **component_budget(program),
                                          "record": use, "source_sha256": source_sha256(code),
                                          **({'code_path': code_path} if code_path else {}),
                                          **({'accepted_warnings': accepted} if accepted else {}),
                                          "draft": draft, "images": images, "warnings": warnings})
            path = Path(output_path or "")
            if not path.is_absolute() or path.suffix.lower() != ".sldprt":
                raise ProgramError("INVALID_PATH", "create requires a new absolute .SLDPRT output_path")
            replacing = path.exists() or path.with_suffix(".shape.json").exists()
            if replacing and not replace:
                raise ProgramError("OUTPUT_EXISTS", "Choose a new output path; existing files are preserved "
                                   "(replace=true rebuilds a part a shape program made, keeping it for revert)")
            refuse_oversized(program, code, specs)
            from ..build_refusals import refuse_folding_tubes
            refuse_folding_tubes(program, accept_warnings)
            from .failed_build import discard_failed, failed_path, keep_failed, open_failed
            if resume and not failed_path(path).is_file():
                raise ProgramError('NO_FAILED_BUILD', 'resume=true goes on from a failed create, and there is none for '
                                   'this output path: create without resume', expected_file=str(failed_path(path)))
            if not self.is_connected:
                connected = self.connect()
                if not connected.get("success"):
                    return connected
            blocked = self.ui_preflight("execute_model_code", {}, mutating=True)
            if blocked:
                return blocked
            parked = self._park_for_replace(path) if replacing else None
            if parked is not None:
                execution['replaced'] = parked
            restart_note = prepare_build_memory(self)
            expect_progress(self._runtime, None, 'create')
            execution.update(native_mutation_started=True, phase='create')
            phase(timer, 'native_create')
            edits = {}
            if resume:
                doc, working = open_failed(self, path)
                execution['resumed_from'] = str(failed_path(path))
                compiler = None
            else:
                made = self.create_new_part()
                if not made.get("success"):
                    return made
                doc = self.app.ActiveDoc
                compiler = ParametricCompiler(self, doc)
            title = self._get_doc_title(doc)
            exchanging = False
            try:
                with command_scope(self.app), build_scope(doc):
                    if resume:
                        # The components equal to the kept ones stay, the reconcile of an edit builds the others.
                        updated = set(changed_components(working['program'], program))
                        edits = reconcile_native(self, doc, working, program, timer=timer)
                        preserved = edits.get('preserved_components') or []
                        execution['resumed'] = {
                            'from': execution['resumed_from'],
                            'kept_components': sum(name not in updated for name in preserved),
                            'updated_components': [name for name in preserved if name in updated],
                            'built_components': list(edits.get('rebuilt_components') or [])}
                        native = working['native']
                    else:
                        native = compiler.compile(program, timer=timer)
                    native['document']=str(path)
                    native['program_hash']=program['program_hash']
                    if program.get('folders'):
                        # model.folder (6.46.0rc66): folders around the features of their components; moves nothing.
                        phase(timer, 'folders')
                        from .shape_folders import sync_folders
                        execution['folders'] = sync_folders(self, doc, program, native)
                    record={'schema_version':2,'model_id':uuid.uuid4().hex,'revision':uuid.uuid4().hex,
                            'program':program,'native':native,'source':code}
                    phase(timer, 'record')
                    record_use = size_of(write_record(doc,record))
                    if program.get('appearances'):
                        phase(timer, 'appearance')
                        from .appearance import apply_program_appearance
                        execution['appearance'] = apply_program_appearance(self, doc, record)
                    from .part_color import apply_program_color
                    colour = apply_program_color(doc, program, (parked or {}).pop('part_color', None))
                    if colour:
                        execution['part_color'] = colour
                if self._get_doc_title(self.app.ActiveDoc) != self._get_doc_title(doc):
                    raise ProgramError("DOCUMENT_CHANGED", "The active document changed during compilation")
                phase(timer, 'save')
                held = parked is not None and 'held_by' in parked
                if held:
                    from .held_replacement import clean_holders, mend_holders, put_in_place, temporary_path
                    built_path = temporary_path(path)
                else:
                    built_path = path
                saved = self.save_document(str(built_path))
                if not saved.get("success"):
                    raise ProgramError("SAVE_FAILED", saved.get("message", "Cannot save native part"))
                if not built_path.is_file() or built_path.stat().st_size == 0:
                    raise ProgramError("SAVE_FAILED", "Native output file is missing")
                if held:
                    # The held part is read again from the new file, in the open documents that use it.
                    phase(timer, 'replace_held')
                    exchanging = True
                    clean = clean_holders(self, parked['held_by'])
                    doc = put_in_place(self, path, built_path, record['revision'])
                    parked.update(mend_holders(self, path, parked['held_by'], clean))
                    if self._get_doc_title(self.app.ActiveDoc) != self._get_doc_title(doc):
                        self.open_document(str(path))
                committed_document = str(path)
                release_undo(doc)
            except Exception as exc:
                # The compiler owns only this newly-created document. Never
                # delete features in a pre-existing user's part during recovery.
                if committed_document is None and not exchanging:
                    # What came out is kept beside the output path, for a look and for resume=true.
                    phase(timer, 'keep_failed')
                    placer = getattr(exc, 'placer', None)
                    if placer is not None:
                        placer.finish()
                    kept = keep_failed(self, doc, path, program, code, getattr(exc, 'compiler', compiler), exc)
                    if kept is None and resume:
                        kept = {'kept': True, 'path': str(failed_path(path)), 'unchanged': True}
                    if kept is not None:
                        execution['failed_build'] = kept
                try:
                    self.app.CloseDoc(self._get_doc_path(doc) or self._get_doc_title(doc) or title)
                except Exception:
                    pass
                if parked is not None:
                    # H-10: the replaced part comes back where it was.
                    execution['replaced'] = {**parked, 'put_back': unpark_replaced(path, parked, self)}
                raise
            native["document"] = str(path)
            native["program_hash"] = program["program_hash"]
            discard_failed(self, path)
            frames = []
            phase(timer, 'checks')
            drafted = draft_for_checks(program)
            warnings = program_warnings(program, drafted)
            warnings.extend(item for item in (nearly_full(record_use),) if item)
            kernel_check = {}
            warnings.extend(body_health_warnings(self, doc, native, report=kernel_check))
            mesh_check = {}
            if validation != 'fast':
                phase(timer, 'mesh_check')
                warnings.extend(built_mesh_warnings(self, doc, native, drafted, warnings, None, mesh_check))
            warnings = settled_warnings(warnings, native, kernel_check, mesh_check)
            warnings.extend(measured_warnings(native))
            keep_part_draft(code, program, drafted)
            from ..part_weight import built as built_weight
            weight, heavier = built_weight(path, native, program, (execution.get('replaced') or {}), drafted)
            warnings.extend(heavier)
            memory = memory_warning(warnings, self._sw_app)
            if restart_note:
                warnings.append(restart_note)
            from ..shape_warnings import ids as warning_ids
            phase(timer, 'sidecar')
            atomic_json_write(str(path.with_suffix(".shape.json")), {
                **record,'native_file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                **committed_state(self, doc, record),
                'warning_ids': warning_ids(finalize_warnings(copy.deepcopy(warnings), program)[0])})
            working_view = {'status': 'SKIPPED_WITHOUT_VIEWS', 'verified': True}
            if observe:
                phase(timer, 'working_view')
                working_view = focus_bodies(self, doc)
                if not working_view['verified']:
                    warnings.append({'code': 'WORKING_VIEW_FAILED', 'details': working_view})
            phase(timer, 'observe')
            if observe:
                observation = self.observe_model(str(path.parent / (path.stem+"_views")),
                    document_path=str(path), expected_revision=observed_revision(doc, record),
                    views=observe if isinstance(observe, list) else None)
                frames = observation.get("data", {}).get("images", [])
                if not observation.get("success"):
                    warnings.append({"code": "OBSERVATION_FAILED", "result": observation})
            phase(timer, 'readback')
            with read_scope(self):
                body_state = {"data": self._shape_body_state()}
                revision = observed_revision(doc,record)
            warnings.extend(extent_warnings(body_state['data'], native, program, drafted))
            invalid_body_followup(warnings, None, None)
            warnings, accepted = finalize_warnings(warnings, program, accept_warnings)
            timings = timer.result()
            component_timings = compiler.component_timings if compiler is not None else edits.get('component_timings')
            if component_timings:
                timings['components'] = dict(component_timings)
            record_timings(path, 'create', timings)
            return self._result(True, "Native shape program created",
                                data={**self._public_shape_native(native),
                                      'revision':revision, 'timings_ms': timings,
                                      "native_mutation_started": True,
                                      "source_sha256": source_sha256(code),
                                      **({'code_path': code_path} if code_path else {}),
                                      **({'accepted_warnings': accepted} if accepted else {}),
                                      **({'memory': memory} if memory else {}),
                                      **({'mesh_check': mesh_check} if mesh_check else {}), **weight,
                                      **({'appearance': execution['appearance']}
                                         if execution.get('appearance') else {}),
                                      **({'part_color': execution['part_color']}
                                         if execution.get('part_color') else {}),
                                      **({'folders': execution['folders']} if execution.get('folders') else {}),
                                      **({'record': record_use} if record_use else {}),
                                      **({'resumed': execution['resumed']} if execution.get('resumed') else {}),
                                      # H-10: the part this create replaced (mode=revert puts it back).
                                      **({'replaced': execution['replaced']} if execution.get('replaced') else {}),
                                      "images": frames, "warnings": warnings,
                                      "working_view": working_view,
                                      "body_state": body_state.get("data", {}),
                                      "program_parameters": program["parameters"],
                                      "elapsed_sec": round(time.monotonic()-started, 3),
                                      "acceptance": "EXECUTED_NOT_DELIVERY_VALIDATED"})
        except Exception as exc:
            predicted, causes = failure_causes(exc, program if execution['native_mutation_started'] else None)
            return self._error(
                getattr(exc, "code", "SHAPE_PROGRAM_FAILED"), str(exc),
                stage=getattr(exc, "details", {}).get("stage", "shape_program"),
                fix=getattr(exc, 'fix', None),
                likely_causes=causes,
                details={**getattr(exc, "details", {}),
                         **({'program_warnings': predicted} if predicted else {}),
                         "committed_document": committed_document,
                         "native_file_preserved": (execution['source_preserved'] if mode=='edit'
                                                   else committed_document is not None),
                         **execution,
                         **failure_trace(exc),
                         "elapsed_sec": round(time.monotonic()-started, 3)})

    @staticmethod
    def _public_shape_native(native):
        keys=('components','status','native_parameter_bindings','in_place_edit',
              'compiler_version','document','program_hash')
        result = {k:native[k] for k in keys if k in native}
        if 'components' in result:
            result['components'] = {name:{k:v for k,v in component.items() if k not in {'native_profile','native_anchor'}}
                                    for name,component in result['components'].items()}
        return result

    def _park_for_replace(self, path):
        """Before create with replace=true, the part a shape program made
        at path goes into its edit history (mode=revert puts it back) and its document is closed. When an edit is
        blocked (H-06 was one), the only way was to close the part, delete the file by hand and create again; the close
        hit H-01. Refuses a file without a program record (a part not made here), an open part with unsaved changes
        and a part another open document holds. {history, previous_sha256, closed} for the answer."""
        sidecar = path.with_suffix('.shape.json')
        if not path.is_file() or not sidecar.is_file():
            raise ProgramError('REPLACE_REFUSED', 'replace=true rebuilds only a part a shape program made (a .SLDPRT '
                               'with its .shape.json): this path holds something else; choose a new output_path',
                               output_path=str(path))
        try:
            record = json.loads(sidecar.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise ProgramError('REPLACE_REFUSED', f'The program record beside the part cannot be read: {exc}',
                               output_path=str(path)) from None
        if not isinstance(record, dict) or not record.get('program'):
            raise ProgramError('REPLACE_REFUSED', 'The record beside the part holds no shape program',
                               output_path=str(path))
        closed, held = False, {}
        doc = self.open_document_at(str(path))
        if doc is not None:
            if bool(com_get(doc, 'GetSaveFlag', default=False)):
                raise ProgramError('DOCUMENT_DIRTY', 'The part to replace is open with unsaved changes: save or close '
                                   'it first (replace keeps the saved file for revert)', document=str(path))
            self.app.CloseDoc(self._get_doc_path(doc) or self._get_doc_title(doc))
            closed = True
            if self.open_document_at(str(path)) is not None:
                # An open assembly or drawing keeps the part loaded; the new
                # one is built beside it and takes its place at the end (held_replacement).
                from .held_replacement import holders_of
                held = {'held_by': holders_of(self, path)}
        from ..part_weight import standing
        size = standing(path, record.get('native'))
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        checkpoint = Path(tempfile.gettempdir()) / 'SolidworksMCP' / ('shape-replace-' + uuid.uuid4().hex + '.SLDPRT')
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, checkpoint)
        entry = keep_history(path, checkpoint, record, checksum)
        if not held:
            path.unlink()
            sidecar.unlink()
        # No previous_revision: the record's revision is its own id, not the document revision the tools take
        # (MCP check of 6.46.0rc58); history and previous_sha256 name the old part.
        # The colour of the part (set_part_color) goes to the part built in its place.
        colour = record.get('part_color')
        return {'history': str(entry), 'previous_sha256': checksum, 'closed': closed, **size, **held,
                **({'part_color': colour} if colour else {})}

    def _revert_shape_program(self, document_path, expected_revision, observe, execution, to=None):
        """Restore the saved state before the last committed edit, or the kept state named by to (its pin label or id);
        no native rebuild."""
        timer = PhaseTimer(self._runtime.record_progress)
        timer.start('preflight')
        path = Path(document_path or '')
        if not path.is_absolute() or not path.is_file():
            raise ProgramError('DOCUMENT_MISMATCH', 'Revert requires the absolute path of a saved part')
        from .shape_observation import activate_target
        activate_target(self, str(path))
        doc, error = self.get_active_doc()
        if error:
            return error
        with read_scope(self):
            record = read_record(doc)
            if not record:
                raise ProgramError('NATIVE_MAPPING_MISSING', 'This document has no embedded shape program')
            if not expected_revision or expected_revision != observed_revision(doc, record):
                from .shape_observation import stale_revision
                raise stale_revision(doc, record, 'Refresh get_model_context before reverting')
            if bool(com_get(doc, 'GetSaveFlag')):
                raise ProgramError('DOCUMENT_DIRTY', 'Save or discard manual changes before reverting',
                                   document=str(path))
        entries = history_entries(path)
        if to is not None:
            from .state_history import find_state
            entry = find_state(path, to)
        elif not entries:
            raise ProgramError('NO_HISTORY', 'No earlier state of this part is kept; history holds the last '
                               f'{HISTORY_DEPTH} edits made by this server, and the states pinned with the expert tool '
                               'history')
        else:
            entry = entries[-1]
        previous = json.loads(entry.with_suffix('.shape.json').read_text(encoding='utf-8'))
        if hashlib.sha256(entry.read_bytes()).hexdigest() != previous.get('native_file_sha256'):
            raise ProgramError('HISTORY_CORRUPT', 'The kept state does not match its record; nothing was changed')
        blocked = self.ui_preflight('execute_model_code', {}, mutating=True)
        if blocked:
            return blocked
        timer.start('checkpoint')
        safety = Path(tempfile.gettempdir()) / 'SolidworksMCP' / ('shape-revert-' + uuid.uuid4().hex + '.SLDPRT')
        safety.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, safety)
        current_sidecar = path.with_suffix('.shape.json')
        sidecar_bytes = current_sidecar.read_bytes() if current_sidecar.is_file() else None
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        journal = getattr(self._runtime, 'journal_sink', None)
        if journal is not None:
            journal(checkpoint=str(safety), source_sha256=checksum, starting_revision=expected_revision,
                    document=str(path))
        execution.update(native_mutation_started=True, source_preserved=None, phase='revert')
        timer.start('restore')
        try:
            self.app.CloseDoc(self._get_doc_path(doc) or self._get_doc_title(doc))
            # 6.46.0rc13: an open assembly that holds the part keeps it loaded and its file locked (held_parts).
            from .held_parts import held_document, put_back
            holders, clean = [], set()
            if held_document(self, path) is not None:
                from .held_replacement import clean_holders, holders_of
                holders = holders_of(self, path)
                clean = clean_holders(self, holders)
            put_back(self, path, entry)
            atomic_json_write(str(current_sidecar), previous)
            opened = self.open_document(str(path))
            if not opened.get('success'):
                raise ProgramError('REVERT_FAILED', opened.get('message', 'Cannot open the restored part'))
            doc = self.app.ActiveDoc
            restored_record = read_record(doc)
            if not restored_record or restored_record.get('revision') != previous.get('revision'):
                raise ProgramError('REVERT_FAILED', 'The restored part does not carry the expected program revision')
            mended = {}
            if holders:
                # The part a replace=true built anew goes again; the mates made on it follow.
                from .held_replacement import mend_holders
                mended = mend_holders(self, path, holders, clean)
                if self._get_doc_title(self.app.ActiveDoc) != self._get_doc_title(doc):
                    self.open_document(str(path))
        except Exception as exc:
            restored = False
            try:
                try: self.app.CloseDoc(str(path))
                except Exception: pass
                from .held_parts import put_back
                how = put_back(self, path, safety)
                if sidecar_bytes is not None:
                    current_sidecar.write_bytes(sidecar_bytes)
                reopened = self.open_document(str(path))
                restored = bool(reopened.get('success') and hashlib.sha256(path.read_bytes()).hexdigest() == checksum)
                if restored and how == 'reloaded':
                    active = self.app.ActiveDoc
                    with read_scope(self):
                        restored = observed_revision(active, read_record(active)) == expected_revision
            except Exception:
                pass
            return self._error(getattr(exc, 'code', 'REVERT_FAILED'), str(exc), document_restored=restored,
                               details={**getattr(exc, 'details', {}), **execution, 'source_preserved': restored,
                                        'native_file_preserved': restored, 'checkpoint': str(safety),
                                        'timings_ms': timer.result(), **failure_trace(exc)})
        if to is None:
            # The restored entry is consumed: a second revert goes one edit further back.
            for stale in (entry, entry.with_suffix('.shape.json'), safety):
                try: stale.unlink()
                except OSError: pass
        else:
            # A named state stays, and what was there goes into the history: a plain revert undoes this one.
            keep_history(path, safety, record, checksum)
        warnings = []
        working_view = {'status': 'SKIPPED_WITHOUT_VIEWS', 'verified': True}
        if observe:
            timer.start('working_view')
            working_view = focus_bodies(self, doc)
            if not working_view['verified']:
                warnings.append({'code': 'WORKING_VIEW_FAILED', 'details': working_view})
        timer.start('observe')
        images = []
        if observe:
            try:
                observed = self.observe_model(str(path.parent / (path.stem + '_views')), document_path=str(path),
                                              expected_revision=observed_revision(doc, restored_record),
                                              views=observe if isinstance(observe, list) else None)
                images = observed.get('data', {}).get('images', [])
                if not observed.get('success'):
                    warnings.append({'code': 'OBSERVATION_FAILED'})
            except Exception as exc:
                warnings.append({'code': 'OBSERVATION_FAILED', 'message': str(exc)})
        timer.start('readback')
        with read_scope(self):
            readback = {'revision': observed_revision(doc, restored_record),
                        'parameters': global_values(doc, restored_record), 'body_state': self._shape_body_state()}
        warnings.extend(extent_warnings(readback['body_state'], restored_record['native']))
        return self._result(True, 'Restored the state before the last edit' if to is None else
                            f'Restored the kept state {to!r}; revert without to undoes this', data={
            **self._public_shape_native(restored_record['native']), 'document': str(path),
            'status': 'NATIVE_GEOMETRY_REVERTED', 'committed_document': str(path), 'native_file_preserved': True, 'native_mutation_started': True,
            **readback,
            'preserved_components': list(restored_record['native'].get('components', {})),
            'rebuilt_components': [], 'added_components': [], 'removed_components': [],
            'edit_strategy': 'restore_saved_state', 'history_depth': len(history_entries(path)),
            **({'restored_state': to} if to is not None else {}), **mended,
            'timings_ms': timer.result(), 'working_view': working_view, 'images': images, 'warnings': warnings,
            'acceptance': 'EXECUTED_NOT_DELIVERY_VALIDATED'})

    def _edit_shape_program(self,code,parameters,document_path,expected_revision,observe,execution=None,
                            patch=None,accept_warnings=None,validation='auto'):
        if execution is None:
            execution = {'native_mutation_started':False, 'source_preserved':None, 'phase':'preflight'}
        path=Path(document_path or '')
        expect_progress(self._runtime, path, 'edit')
        timer=PhaseTimer(self._runtime.record_progress)
        timer.start('preflight')
        previous_ids=previous_warning_ids(path)
        restart_note=prepare_build_memory(self) if path.is_absolute() and path.is_file() else None
        restart_note=execution.pop('restart_note',None) or restart_note
        if not path.is_absolute():
            raise ProgramError('DOCUMENT_MISMATCH','Edit requires the absolute path of a saved part')
        if not path.is_file(): raise ProgramError('DOCUMENT_UNSAVED','Save the document before editing')
        from .shape_observation import activate_target, stale_revision
        activate_target(self,str(path))
        doc,error=self.get_active_doc()
        if error: return error
        # Without views the camera is left alone: framing costs seconds and nobody looks at it.
        views_wanted=bool(observe)
        # The preflight reads run in one command scope: outside it each COM read of a large part
        # costs 0.1-0.4 s (the record alone is 150+ property reads).
        with read_scope(self):
            record=read_record(doc)
            if not record: raise ProgramError('NATIVE_MAPPING_MISSING','This document has no embedded shape program')
            if not expected_revision or expected_revision!=observed_revision(doc,record):
                raise stale_revision(doc,record,'Refresh get_model_context before editing')
            if bool(com_get(doc,'GetSaveFlag')):
                raise ProgramError('DOCUMENT_DIRTY','Save manual changes before transactional editing',
                                   document=str(path))
            execution['source_preserved'] = True
            patched=patch is not None
            given=code
            code,program,changed_lines=edited_program(record,code,patch,parameters,lambda:global_values(doc,record))
            again=execution.get('built_again') or ()
            reconcile,_,_=prepare_reconcile(record,program,again)
            if program.get('folders'):
                from .shape_parametric import feature_inventory
                from .tree_edits import refuse_folder_conflicts
                refuse_folder_conflicts(record['program'],program,lambda:feature_inventory(self,doc),
                                        record['native'].get('ownership'),reconcile.get('deleted') or ())
            updated=changed_components(record['program'],program)
            focus_names=changed_body_names(record['program'],program,record['native'].get('components',{}))
            before_bodies=body_facts(self,doc,focus_names)
        # A record that cannot fit is refused before the first native change.
        from ..record_codec import refuse_oversized
        refuse_oversized(program,code,before=record)
        from ..build_refusals import refuse_folding_tubes
        refuse_folding_tubes(program,accept_warnings,set(reconcile['build'])|set(updated))
        blocked=self.ui_preflight('execute_model_code',{},mutating=True)
        if blocked: return blocked
        timer.start('checkpoint')
        checkpoint=Path(tempfile.gettempdir())/'SolidworksMCP'/('shape-edit-'+uuid.uuid4().hex+'.SLDPRT')
        checkpoint.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,checkpoint)
        from ..part_weight import built as built_weight, standing
        weight_before=standing(path,record['native'])
        checksum=hashlib.sha256(path.read_bytes()).hexdigest()
        # Recovery after a lost owner process needs these facts in the session journal.
        journal=getattr(self._runtime,'journal_sink',None)
        if journal is not None:
            journal(checkpoint=str(checkpoint),source_sha256=checksum,starting_revision=expected_revision,
                    document=str(path))
        working=copy.deepcopy(record)
        committed=False
        if views_wanted and focus_names:
            timer.start('working_view')
            focus_bodies(self, doc, focus_names)
        execution.update(native_mutation_started=True, source_preserved=None, phase='native_edit')
        try:
            timer.start('native_update')
            with command_scope(self.app), build_scope(doc):
                if (reconcile['remove'] or reconcile['build'] or reconcile['added_parameters'] or
                        reconcile.get('removed_parameters')):
                    # A part whose file is the one the last commit wrote has no hand
                    # edits to look for, so only what this edit touches is compared with the record.
                    from .revision_state import committed_bytes
                    edits=reconcile_native(self,doc,working,program,timer=timer,again=again,
                                           full=validation=='full' or not committed_bytes(path,checksum))
                else:
                    edits=update_native(self,doc,working,program,timer=timer,changed=set(updated))
                if Path(self._get_doc_path(self.app.ActiveDoc)).resolve()!=path.resolve():
                    raise ProgramError('DOCUMENT_CHANGED','Active document changed during edit')
                if program.get('folders') or working['native'].get('folders'):
                    # model.folder (6.46.0rc66): the folders follow the program; no feature moves.
                    timer.start('folders')
                    from .shape_folders import sync_folders
                    execution['folders']=sync_folders(self,doc,program,working['native'])
                timer.start('record')
                working.update(program=program,source=code,revision=uuid.uuid4().hex)
                working['native']['program_hash']=program['program_hash']
                # The record names the part where it is now: a copied or moved part kept the path it was created at,
                # and the edit answered that (the user's original) as its document (6.46.0rc62, a copy of a game model).
                working['native']['document']=str(path)
                execution['record']=size_of(write_record(doc,working))
                # The colours of the bodies this edit changed. Every face of
                # a large part took 25.6 s for two small bodies; a program with mirrors keeps the whole repaint (the
                # colours of the mirror copies follow their seeds).
                painted=paint_scope(record['program'],program,working)
                if program.get('appearances'):
                    # Rebuilt faces come back uncoloured: every rule is applied again.
                    timer.start('appearance')
                    from .appearance import apply_program_appearance
                    execution['appearance']=apply_program_appearance(self,doc,working,bodies=painted)
                if program.get('part_color'):
                    # One value of the part, whatever was rebuilt.
                    from .part_color import apply_program_color
                    execution['part_color']=apply_program_color(doc,program)
                # D6: the rules the part keeps (set_face_colors keep=true) come after the program colours.
                from .colour_rules import apply_kept
                kept=apply_kept(self,doc,working,include_program=False,reason='edit',bodies=painted)
                if kept:
                    execution['colour_rules']=kept
            timer.start('save')
            saved=self.save_document(str(path))
            if not saved.get('success'): raise ProgramError('SAVE_FAILED',saved.get('message','Cannot save edit'))
            committed=True
        except Exception as exc:
            restored=False
            try:
                self.app.CloseDoc(self._get_doc_path(doc) or self._get_doc_title(doc))
                # 6.46.0rc13: a part held by an open assembly is read again from its file (held_parts).
                from .held_parts import put_back
                how=put_back(self,path,checkpoint)
                opened=self.open_document(str(path))
                restored=bool(opened.get('success') and hashlib.sha256(path.read_bytes()).hexdigest()==checksum)
                if restored and how=='reloaded':
                    # The bytes alone do not prove it: the part read again must be the state the edit started from.
                    active=self.app.ActiveDoc
                    with read_scope(self):
                        restored=observed_revision(active,read_record(active))==expected_revision
            except Exception:
                pass
            if restored and len(again)<3:
                # A crumb of a cut came or went with the new values: once more, with that cut built anew.
                from .boolean_crumbs import holders
                found=holders(getattr(exc,'details',{}),program)-set(again)
                if found:
                    execution.update(built_again=sorted({*again,*found}),restart_note=restart_note)
                    logger.info('An edit in place stopped at a crumb, building anew: %s',', '.join(sorted(found)))
                    checkpoint.unlink(missing_ok=True)
                    return self._edit_shape_program(given,parameters,document_path,expected_revision,observe,execution,
                                                    patch,accept_warnings,validation)
            predicted,causes=failure_causes(exc,program)
            return self._error(getattr(exc,'code','NATIVE_EDIT_FAILED'),str(exc),
                stage=getattr(exc,'details',{}).get('stage','native_edit'),
                document_restored=restored,
                fix=getattr(exc,'fix',None) if restored else None,
                likely_causes=causes,
                details={**getattr(exc,'details',{}), **execution, 'source_preserved':restored, 'native_file_preserved':restored,
                         'checkpoint':str(checkpoint),'committed':committed,
                         **({'program_warnings':predicted} if predicted else {}),
                         'timings_ms':timer.result(),**failure_trace(exc)})
        finally:
            if committed:
                # The pre-edit state becomes the newest history entry for mode="revert".
                try: keep_history(path,checkpoint,record,checksum)
                except Exception:
                    try: checkpoint.unlink(missing_ok=True)
                    except OSError: pass
        timer.start('checks')
        drafted=draft_for_checks(program)
        warnings=program_warnings(program,drafted)
        from ..record_codec import nearly_full
        warnings.extend(item for item in (nearly_full(execution.get('record')),) if item)
        changed_names=set(changed_body_names(record['program'],program,working['native'].get('components',{})) or [])
        # R-04: validation='auto' (the default) checks only the changed bodies when they are fewer than half of the
        # part; export_model checks every body before delivery.
        all_bodies={name for item in working['native'].get('components',{}).values() for name in item.get('bodies',[])}
        fast=validation=='fast' or (validation=='auto' and bool(changed_names) and
                                    len(changed_names)*2<len(all_bodies))
        validation_used=('fast' if validation=='fast' else 'fast (auto)' if fast else 'full')
        # fast: the kernel check and exact extents cover only the bodies this edit changed.
        kernel_check={}
        warnings.extend(body_health_warnings(self,doc,working['native'],names=changed_names if fast else None,
                                             report=kernel_check))
        mesh_check={}
        if validation!='fast':
            # The meshes of the changed bodies, of all of them on validation='full'.
            timer.start('mesh_check')
            warnings.extend(built_mesh_warnings(self,doc,working['native'],drafted,warnings,
                                                changed_names if changed_names and validation!='full' else None,
                                                mesh_check))
        warnings=settled_warnings(warnings,working['native'],kernel_check,mesh_check)
        warnings.extend(measured_warnings(working['native'],record['native']))
        keep_part_draft(working.get('source'),program,drafted)
        weight,heavier=built_weight(path,working['native'],program,weight_before,drafted)
        warnings.extend(heavier)
        release_undo(doc)
        memory=memory_warning(warnings, self._sw_app)
        if restart_note:
            warnings.append(restart_note)
        focus_names = changed_body_names(record['program'], program, working['native'].get('components', {}))
        working_view = {'status': 'SKIPPED_WITHOUT_VIEWS', 'verified': True}
        if views_wanted:
            timer.start('working_view')
            working_view = focus_bodies(self, doc, focus_names or None)
            if not working_view['verified']:
                warnings.append({'code':'WORKING_VIEW_FAILED', 'details':working_view})
        timer.start('sidecar')
        from ..shape_warnings import ids as warning_ids
        try: atomic_json_write(str(path.with_suffix('.shape.json')),{
            **working,'native_file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            **committed_state(self,doc,working),
            'warning_ids':warning_ids(finalize_warnings(copy.deepcopy(warnings),program)[0])})
        except Exception as exc: warnings.append({'code':'SIDECAR_WRITE_FAILED','message':str(exc)})
        images=[]
        if views_wanted:
            timer.start('observe')
            try:
                observed=self.observe_model(str(path.parent/(path.stem+'_views')),
                    document_path=str(path), expected_revision=observed_revision(doc, working),
                    views=observe if isinstance(observe, list) else None)
                images=observed.get('data',{}).get('images',[])
                if not observed.get('success'): warnings.append({'code':'OBSERVATION_FAILED'})
            except Exception as exc:
                warnings.append({'code':'OBSERVATION_FAILED','message':str(exc)})
        # A read-back failure cannot undo a successful native save. Report the
        # commit explicitly so the caller does not repeat a completed mutation.
        timer.start('readback')
        revision=None
        values=None
        body_state={}
        changed_bodies=[]
        try:
            with read_scope(self):
                revision=observed_revision(doc,working)
                values=global_values(doc,working)
                body_state=self._shape_body_state(changed_names if fast else None)
                changed_bodies=body_changes(before_bodies,body_facts(self,doc,focus_names))
        except Exception as exc:
            warnings.append({'code':'POST_COMMIT_READ_FAILED','message':str(exc),
                             'recovery':'Refresh get_model_context before the next edit'})
        warnings.extend(extent_warnings(body_state,working['native'],program,drafted))
        invalid_body_followup(warnings,str(path),revision)
        warnings,accepted=finalize_warnings(warnings,program,accept_warnings,previous_ids)
        # A definition update preserves every component; say so in the same terms.
        component_timings=edits.pop('component_timings',None)
        edits={'preserved_components':list(working['native'].get('components',{})),'rebuilt_components':[],
               'removed_components':[],'added_components':[],'edit_strategy':'definition_update',**edits}
        timings=timer.result()
        if component_timings:
            timings['components']=component_timings
        record_timings(path,'edit',timings)
        overhead=overhead_hint(timings)
        return self._result(True,'Native shape definitions updated',data={
            **self._public_shape_native(working['native']),**edits,'document':str(path),'status':'NATIVE_GEOMETRY_UPDATED',
            'updated_components':updated,'changed_bodies':changed_bodies,
            'committed_document':str(path),'native_file_preserved':True,'native_mutation_started':True,
            'revision':revision,'parameters':values,'body_state':body_state,
            'changed_source_lines':changed_lines,'patch_applied':patched,
            'source_sha256':source_sha256(code),
            **({'accepted_warnings':accepted} if accepted else {}),
            **({'memory':memory} if memory else {}),
            **({'mesh_check':mesh_check} if mesh_check else {}),**weight,
            **({'appearance':execution['appearance']} if (execution or {}).get('appearance') else {}),
            **({'colour_rules':execution['colour_rules']} if (execution or {}).get('colour_rules') else {}),
            **({'folders':execution['folders']} if (execution or {}).get('folders') else {}),
            **({'record':execution['record']} if (execution or {}).get('record') else {}),
            **({'built_again':execution['built_again']} if execution.get('built_again') else {}),
            'history_depth':len(history_entries(path)),
            'timings_ms':timings,'validation':validation_used,
            **({'overhead':overhead} if overhead else {}),
            'working_view':working_view,
            'images':images,'warnings':warnings,'acceptance':'EXECUTED_NOT_DELIVERY_VALIDATED'})
