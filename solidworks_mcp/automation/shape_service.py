"""Application boundary for composing and observing native shape programs."""

from __future__ import annotations

import hashlib
import json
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
from .com_utils import com_get, command_scope, build_scope, read_scope, typed
from .runtime import atomic_json_write, PhaseTimer, phase


def crop_to_content(frame, margin=.04, threshold=24):
    """Crop a captured view to its drawn pixels plus a margin; the frame record follows the file."""
    from PIL import Image, ImageChops
    path = Path(frame['path'])
    with Image.open(path) as source:
        image = source.convert('RGB')
    background = Image.new('RGB', image.size, image.getpixel((2, 2)))
    difference = ImageChops.difference(image, background).convert('L').point(lambda v: 255 if v > threshold else 0)
    box = difference.getbbox()
    if box is None:
        return frame
    pad = int(max(image.size) * margin)
    left, top = max(0, box[0] - pad), max(0, box[1] - pad)
    right, bottom = min(image.size[0], box[2] + pad), min(image.size[1], box[3] + pad)
    if (right - left) * (bottom - top) >= .95 * image.size[0] * image.size[1]:
        return frame
    image.crop((left, top, right, bottom)).save(path)
    frame['crop_px'] = [left, top, right, bottom]
    frame['size_px'] = [right - left, bottom - top]
    if frame.get('sha256'):
        frame['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    return frame
from .shape_working_view import focus_bodies, changed_body_names, changed_components


SHAPE_INSTRUCTIONS = """Native parametric SolidWorks modeling from a short Python shape program
(mm; Y up, X width, Z depth). A native build takes minutes, a draft about a second: iterate
on the draft, build once.
1. get_model_context: document, revision, parameters, bodies.
2. model_api_lookup(topic="all") once: constructors, pitfalls, workflow, examples.
3. Draft: execute_model_code(mode="analyze", code, draft_views=["front","right"]) returns predicted
   extents and silhouettes without SolidWorks. With reference images run compare_reference per
   view and fix reliable proportion mismatches; do not loosen tolerance to pass the draft.
4. Build once: mode="create" with a new absolute output_path; read the views and warnings.
5. Change with mode="edit" and patch=[{old,new}] (or parameters), batching related changes: each
   edit is a full rebuild; mode="revert" undoes the last edit.
6. Verify with inspect_model (body_pairs, printability), compare_reference(document_path,
   source='native') and, with a 3D reference, compare_mesh.
7. Deliver with export_model.
A call waits as long as the MCP client allows (get_executor_status: client); a longer operation
answers RUNNING with an operation_id: collect it with wait_operation, do not retry or reconcile. Failed calls carry recommended_actions with the exact next call.
probe_reference measures a reference mesh (sections, relief, creases, fits); compare_mesh also
reports turned faces and moved creases. expert_tools covers everything else.
"""


API = {
    "coordinate_system": {"unit": "mm", "up": "Y", "width": "X", "depth": "Z"},
    "constructors": {
        "model.parameter": "parameter(name, value, *, unit='mm') -> expression (mm or ratio)",
        "model.frame": "frame(*, origin=(0, 0, 0), rotation=(0, 0, 0)) -> Frame; radians, extrinsic X/Y/Z then translation",
        "model.place": "place(name, components, *, frame) -> component; consumes inputs; accepts a single component/name or a sequence",
        "model.sectioned_solid": "sectioned_solid(name, sections, *, center_xz=(0, 0), axis='Y', origin=None, spans='smooth') -> component; sections are (y, rx, rz); axis X: (x, ry, rz), axis Z: (z, rx, ry), heights from origin; a section may add the offset of its centre in the same two directions, (z, rx, ry, cx, cy): a leaning or curved loft axis; spans='linear' gives ruled spans between neighbouring sections instead of one smooth loft; spans='auto' builds one smooth loft and, where SolidWorks rejects it, smooth pieces split at the failing spans (the answer says where: components[name].split_at)",
        "model.loft": "loft(name, sections, *, axis='Z', origin=(0, 0, 0), spans='linear') -> component; polygon sections [{'at': height, 'points': [(a, b), ...]}, ...] with the same number of points, vertex k of every section joined to vertex k of the next; (a, b) are the cross directions of the axis (Z: X, Y; Y: X, Z; X: Y, Z) relative to origin; spans='linear' ruled spans (a tapering duct), 'smooth' one smooth loft",
        "model.half_space": "half_space(name, point, normal, *, size=60) -> component; a size x size x size slab on the side of the plane through point that the constant normal points to; combine it as a difference to cut by the plane (one prism and one placement natively, parametric point)",
        "model.plane_cut": "plane_cut(name, component, point, normal, *, size=60) -> component; component minus half_space(name + '_Cut', point, normal): cut a body by an inclined plane without a helper",
        "model.accept_warning": "accept_warning(code, *, component=None, min_gap_mm=None, warning_id=None, reason=None); a known harmless warning leaves warnings (listed in accepted_warnings), e.g. model.accept_warning('NEAR_COINCIDENT_CUT', component='SillGroove', min_gap_mm=0.1)",
        "model.tube": "tube(name, points, radius) -> component with start/end; points are (x,y,z); two points give an analytic cylinder (1 cylindrical face, 2 planar ends), more points a swept tube",
        "model.dome": "dome(name, radius, height, *, center=(0, 0, 0), axis='Y') -> component; spherical cap, center at base, height <= radius; axis X/Y/Z or -X/-Y/-Z points from the base to the apex",
        "model.ellipsoid": "ellipsoid(name, radii, *, center=(0, 0, 0), approximate=False) -> component; exact rz/rx constant, otherwise opt in to approximate",
        "model.variable_tube": "variable_tube(name, points, radii)",
        "model.rounded_prism": "rounded_prism(name, width, height, depth, corner_radius, *, center=(0, 0, 0), axis='Z') -> component; extruded along axis: Z has width on X and height on Y, Y has width X and height Z, X has width Z and height Y; corner_radius = min(width, height)/2 is a slot (stadium) with true cylindrical ends, a cylinder when width == height; corner_radius = 0 is a plain box",
        "model.prism": "prism(name, points, depth, *, center=(0, 0, 0), axis='Z') -> component; closed polygon of 3-64 (a, b) points relative to center, extruded symmetrically along axis: Z has a on X and b on Y, Y has a on X and b on Z, X has a on Z and b on Y; straight edges, concave outlines allowed, crossing ones rejected",
        "model.fillet": "fillet(name, component, radius, *, edges='all') -> component; native constant-radius Fillet, consumes component; edges: 'all', {'planar_loop': {'axis': 'Z', 'side': 'max'}}, {'between': [A, B]} (after Booleans the faces are told apart by the draft surfaces of A and B) or {'faces_between': [A, B]}: a face fillet between the faces of A and the faces of B, the valley between two lofts. A size that fails reports largest_buildable_mm, found by halving and bisection",
        "model.chamfer": "chamfer(name, component, distance, *, edges='all') -> component; native 45 degree Chamfer with the same edge selectors",
        "model.face_anchor": "face_anchor(host, *, origin, direction) -> deferred attachment; ray-normal plane, constant direction",
        "model.anchored_extrude": "anchored_extrude(name, anchor, profile, depth) -> separate solid; circle/ellipse/rounded_rectangle profile",
        "model.combine": "combine(name, components, *, operation='union', expected_bodies=1); operation is 'union', 'difference' or 'intersection'; components is a sequence of components/names, e.g. [body, cutter]; difference subtracts every later component from the first; intersection keeps what all of them share. expected_bodies is an assertion checked after the native Boolean. Analyze uses the declared count and warns UNION_DISCONNECTED_PREDICTED when the drafted inputs of a single-body union do not touch.",
        "model.copy": "copy(name, component) -> component; a second, independent copy of a component in the same place (its whole recipe is built again under the names <name>_<original>); the original stays usable. Use it to cut a detachable part out of a body and keep the body",
        "model.split": "split(name_in, name_out, component, cutter, *, outer_cutter=None) -> (inside, rest); inside = component intersected with cutter, rest = component minus outer_cutter (or cutter). For a removable plate with clearance build the cutter twice, the second one clearance larger, and pass it as outer_cutter. Consumes component, cutter and outer_cutter",
        "model.appearance": "appearance(target, rgb, *, surface_kind=None, bbox=None, transparency=None); colours the faces the target component made (and the components it consumed) after every create and edit; rgb is (r, g, b) 0-255 or '#rrggbb'; surface_kind plane|cylinder|cone|sphere|torus|bspline and bbox ((min), (max)) narrow the faces; later calls win; bodies made by a mirror copy the colour of the mirror-image face. Not part of the program hash: changing colours rebuilds nothing; the answer reports appearance {faces_painted, per_body}",
        "model.surface_patch": "surface_patch(name, host, mask, thickness, *, offset=0, inward=False) -> curved skin; direct unconsumed supported host, consumes mask",
        "model.surface_point": "surface_point(host, *, fraction=0.5, angle=0)",
        "model.path_point": "path_point(host, *, segment=0, fraction=0.5)",
        "model.path_tangent": "path_tangent(host, *, segment=0, fraction=0.5)",
        "model.revolve": "revolve(name, profile, *, center_xz=(0, 0), axis='Y', origin=None, closed=False) -> component; profile is (height, radius) stations along the axis from origin; heights must not decrease: two stations at one height make a vertical step (a flat ring face), e.g. [(0, 5), (10, 5), (10, 8), (20, 8)]. With closed=False the outline is closed through the axis (a solid of revolution); closed=True takes the stations as a closed outline that need not touch the axis (ring, bushing). center_xz (default Y axis only) and origin are mutually exclusive: give origin=(x, y, z) together with axis='X'|'Z', or center_xz=(x, z) for the Y axis, never both",
        "model.surface_panel": "surface_panel(name, *, radius, angles, heights, depth, host='cylinder', axis='Y', origin=(0, 0, 0), mode='cut', outline='rect', line_width=None, corner_radius=0, reach=None) -> component; a panel on a cylinder (or sphere) of radius about axis through origin: angles=(a0, a1) degrees about the axis (Y: 0 = +Z toward +X), heights=(h0, h1) along it. outline='rect' is the whole panel (a recess cutter or a raised plate), 'frame' a groove line_width wide centred on the four edges. mode='cut' reaches from depth below the surface to reach (default max(1, 2*depth)) above it: combine it as a difference; mode='raise' stands depth proud and sinks depth/2 into the host: combine it as a union. One line, one component and one node of the 512: natively one sweep of the section along an arc about the axis (a frame: two sweeps and a cut inside the component), no equation-manager entry; an edit of its angles, heights or radius rewrites the curves in place. host='sphere': heights from the sphere centre at origin, inside the inner radius. At most 180 degrees per panel; corner_radius must be 0",
        "model.mirror": "mirror(name, components, *, plane='Right') -> copied component; Right is X=0; components is a sequence of components/names, e.g. [seed] even for one component",
        "model.pattern": "pattern(name, components, *, count, step=None, axis=None, center=(0, 0, 0)) -> copied component; components is a sequence of components/names, e.g. [seed] even for one component; step=(dx, dy, dz) gives the count-1 copies in a row, each moved by one more step; axis='Y' (with center) gives the count-1 copies spread over a full circle about that axis through center. One native pattern feature instead of count placed components. count includes the seed and is a constant; like mirror the seed stays its own component, so combine both: model.combine('Teeth', [tooth, row])",
    },
    "math": "Symbolic (follow parameters into native equations): + - * /, sin(), cos(), sqrt(), tan() (sin/cos), hypot() (sqrt), radians(), degrees(), pi. Numbers only (a parameter expression raises SYMBOLIC_FUNCTION): atan(), atan2(), asin(), acos(), floor(), ceil(), exp(), log(), fabs(), copysign(), e. Branch/loop counts must use constants: model.value(parameter) is rejected because it would freeze a native dependency.",
    "code": "Use the injected model. No imports, classes, with, global or nonlocal. Supported: functions (def, lambda), if/else, for and while loops (the program stops after 50000 executed lines or 50000 while iterations), comprehensions, tuples/lists/dicts, f-strings. Builtins: range (at most 10000 items), len, min, max, abs, round, sum, enumerate, zip, reversed, sorted, any, all, map, filter, divmod, isinstance, float, int, bool, str, list, tuple, dict, set, frozenset, print (into stdout of the answer), ValueError. Math: see topic math. Names and attributes starting with _ are reserved. Booleans of parameter expressions are refused (SYMBOLIC_CONDITION): branch on constants.",
    "parameters": "Native global variables drive parameter dimensions and equation curves. Parameters must be positive; coordinates may be signed. mm and ratio are supported. Full native rebuild needs ForceRebuild3 / Ctrl+Q.",
    "draft": "execute_model_code(mode='analyze', code=..., draft_views=['front','right'], draft_components=[names], draft_directory=None) evaluates the program without SolidWorks in milliseconds. The answer always carries draft {bbox, size, bodies: {name: [min_x,min_y,min_z,max_x,max_y,max_z]}, estimated: [names]} in mm; draft_views adds silhouette images (front, back, right, left, top, bottom; same directions as the native standard views), draft_components adds extents of named components, consumed ones included. Every primitive is a closed mesh from the same formulas as its native recipe (64 segments per circle) and every combine (union, difference, intersection), mirror, pattern and placement is evaluated on these meshes (manifold3d), so extents and silhouettes of bodies with cuts are those of the built part to about 0.05 mm, 1-2 s for a 300-component program (draft.method says which engine ran). Bodies listed in estimated depend on native faces (surface_patch, anchored_extrude) and are upper bounds. warnings predict native failures: TUBE_BEND_TOO_TIGHT (a tube path bends tighter than the tube radius), SURFACE_PATCH_WIDE_MASK (a mask almost as wide as its curved host) and NEAR_COINCIDENT_CUT (a cutter face stops gap_mm short of a parallel face of its body, within 5 degrees and under 0.3 mm: the native body keeps a skin that thin or fails; component is the cutter, body the body, target_component the component whose face bounds the skin, line its program line). compare_reference(image_path, view, code=... | document_path=..., height_mm=None, levels=24, tolerance_mm=1.5, align='bbox'|'origin', source='draft'|'native') compares the model silhouette with a reference image; source='native' with document_path uses the tessellation of the bodies as built instead of the draft: iou, reference_size_mm, model_size_mm, delta_size_mm, worst (levels with the largest deviation: y_mm, reference and model [left, right] extents in mm, delta_left, delta_right, delta_width, or missing), profile (all levels) and an overlay image (red: model outside the reference, blue: reference not covered). height_mm is the real height of the reference silhouette; without it both are scaled to the same height and only proportions are compared. A level passes when the model matches within tolerance_mm at a height within tolerance_mm of the level (model_y_mm reports the height used), so a horizontal edge that is slightly off does not fail the level it crosses. A warning REFERENCE_MATCHES_OPPOSITE_VIEW means the image shows the other side (use left instead of right). With analyze(document_path, patch) the draft shows the effect of a patch before the edit.",
    "lifecycle": "mode='revert' (document_path, expected_revision) restores the saved state before the last edit in seconds, up to three edits back; states are kept in .solidworks-mcp-history beside the part. analyze is COM-free. create needs a NEW absolute output_path .SLDPRT. edit needs document_path (an open part is activated, a closed one opened) and a fresh expected_revision, plus one of: patch=[{old,new}] exact replacements in the embedded program (preferred: small input, nothing else can change; each old must occur exactly once, else PATCH_NOT_FOUND/PATCH_NOT_UNIQUE before any mutation), code with a complete revised program, or only parameters. A patch or parameter-only edit keeps current native parameter values. analyze with document_path and patch/code returns plan {would_rebuild, would_add, would_remove} without mutation. Answers are compact: revision, parameters, bodies, rebuilt/added/removed components, preserved_count, warnings, timings_ms, rebuild_mode, request_receipt; verbose=true returns the full legacy form. A failed edit restores the saved part and its revision. rebuild_mode forced_twice means SolidWorks left equation curves stale after the first forced rebuild and a second one fixed it; NATIVE_REBUILD_STALE means it did not and the part was restored. request_receipt.replayed=true: this identical request ran before and was answered from its receipt. A repeat runs again (request_receipt.attempt) when nothing would be duplicated: a create that left no file, or the same edit after revert. An identical edit that failed is not run again (message starts with Not executed again): change the program or pass a new idempotency_key. The revision of a saved part does not depend on the spelling of its path.",
    "edit": "Definition edits update existing curves/equations. Topology edits rebuild only affected components and dependent Boolean/Mirror nodes, removing owned obsolete features. Independent IDs survive. New parameters can be added; retain old declarations and units. Unmanaged feature changes are rejected for topology edits. get_model_context reports conditional edit compatibility by default; check_edit_compatibility=True explicitly checks the feature inventory without changing ownership. document_editable means an embedded program is available, not guaranteed edit success. Compiler v2 files retain same-topology editing; v3 ownership metadata is required for reconciliation.",
    "tube_path": "C1 piecewise cubic Hermite interpolation through supplied points; the tangent at an interior point is half the chord between its neighbours, at an end point it is the chord of the end segment; no mesh rings. The path must bend more gently than the tube is thick (warning TUBE_BEND_TOO_TIGHT): space the points evenly and start a tube that seats on a flat face with two points in line with the face normal. variable_tube lofts one circular station per point along the same path.",
    "placement": "Construct in local coordinates, then model.place(name, component_or_list, frame=model.frame(origin=..., rotation=...)). Rotations about world X, Y, Z are applied in that order around (0,0,0), followed by translation. Radians may be ratio parameter expressions. Active rotations require 0 < abs(angle) < 2*pi; active translations cannot start at zero. Keep each active axis nonzero with the same sign for direct native parameter cycling; source edits that change active axes/signs rebuild placement and dependents. An identity frame is useful for points but place rejects a no-op. The compiler creates one fixed axes sketch and at most three equation-driven rotation features plus one translation; no per-point helper geometry. Selected solids move together and are consumed. frame.point/direction can be used without place. Same-topology edits retain IDs. Use resulting components for later operations; shape-family anchors follow single-seed placements, not Boolean faces. SW2026 edge-angle updates may require a second native rebuild after reopening. The compiler detects dimension/feature lag, performs at most one extra native pass and verifies it. Read-only observation/inspection/export reject NATIVE_REBUILD_PENDING; context reports pending values. Standalone angle edits may need a second Ctrl+Q, without Python regeneration.",
    "edges": "fillet(name, component, radius, edges=...) and chamfer(name, component, distance, edges=...) are native features owned by the program: they consume the component, rebuild when geometry upstream changes, and their size is an expression of the parameters. Edge selectors never use face numbers: 'all' (every edge of the body); {'planar_loop': {'axis': 'X'|'Y'|'Z', 'side': 'min'|'max'}} (outer contour of the planar face that is extreme along the axis); {'between': [A, B]} (edges where faces that came from component A meet faces from component B after a combine). A size the kernel cannot build fails explicitly and the edit rolls back; reduce the size or narrow the edge set. Changing the selector rebuilds the feature; changing only the size is a definition update.",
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
    "execution": "CAD tools run serially on one STA owner. How long one call may wait depends on the MCP client (get_executor_status: client.transport). Claude Code as the direct client (clientInfo claude-code: the server registered in Claude Code's own MCP config) and clients named in SOLIDWORKS_MCP_LONG_WAIT_CLIENTS wait SOLIDWORKS_MCP_LONG_WAIT_SEC (600 s) by default and up to SOLIDWORKS_MCP_MAX_WAIT_SEC (1200 s): a build or export comes back in one call. The Claude desktop app bridge (local-agent-mode-*) cuts every call at 60 s whatever the progress and then restarts the MCP server, which orphans the running operation, so there a call waits at most SOLIDWORKS_MCP_SYNC_WAIT_SEC (45 s) and a longer wait_sec or execution_timeout_sec is shortened. SOLIDWORKS_MCP_LONG_WAIT=1 or 0 forces long waits on or off for every client. MCP progress notifications go out at least every 10 s while a call waits. A wait never bounds COM execution. A longer operation keeps running and the call returns success with status RUNNING, operation_id, elapsed_sec and stage: call wait_operation(operation_id) until it returns the original tool result, views included. This is not an error: do not retry, and reconcile_session is not needed; continue with the revision from that result. While an operation runs, other CAD tools answer CAD_SESSION_BUSY with its operation_id; COM-free tools (wait_operation, get_executor_status, get_request_status, model_api_lookup, measure_reference, analyze, compare_reference with the draft source) keep working. Waiting or client cancellation never cancels or alters the operation. Only a really unknown outcome quarantines CAD until reconcile_session(operation_id): the owning MCP process exited (get_executor_status reports owner_alive=false), a native client was killed, a UI watchdog abandoned the call, or a failed mutation could not confirm its rollback. An orphaned/killed native client additionally needs a verified SolidWorks restart. No automatic retry or delivery acceptance. Public MCP shape mutations derive durable keys automatically; optional idempotency_key binds tool/document/starting revision/payload. Identical retries return historical results only when the saved file, native clean state, configuration and model identity still match; a create that left no file and a completed request whose document is back at its starting state (after revert) run again instead, and an identical edit that failed answers Not executed again. Conflicts and unknown receipts never execute. get_executor_status also reports server.version, code_changed_since_start (reconnect the MCP server) and SolidWorks memory; after a SOLIDWORKS_MEMORY_HIGH warning save and run expert_tools restart_solidworks. get_request_status is COM-free. Explicit keys on legacy mutations and plan_id require document_path/expected_revision. Raw ui_guard runs a UI-only isolated monitor on the same STA operation; automatic Modify recovery requires an active tracked com_get call, exact operation identity and expected dialog text.",
    "delivery": "export_model(document_path, expected_revision, directory, expected_bodies=None, deviation_mm=.02, mesh_cleanup=none|bounded, diagnostics_directory=None, replace=False). New directory, or replace=true to republish atomically over a directory that holds only an earlier export_model delivery (any other existing directory is refused with OUTPUT_EXISTS). Per-body files are stl/<BodyName>.stl: stable across rebuilds and body reordering. All visible solids, saved clean source. Checked native bytes, kernel/extrema, STEP units/body counts, closed oriented STL topology and volume. Strict default mesh_cleanup=none preserves raw tessellation. Opt-in bounded cleanup welds sub-resolution seams (maximum displacement .00006 mm), removes at most ten collapsed facets and flips at most 64 inconsistent facets, with tighter count-relative limits. It refuses open/nonmanifold edges, duplicate facets and multiple shells; valid raw hollow meshes pass unchanged. The unchanged structural validator checks the written float32 STL. Raw STL, hashes and every changed facet are retained in the delivery audit. A rejected STL is kept in diagnostics_directory, or by default in a new temporary folder (details.diagnostics_directory); no partial delivery. A bbox rejection names every axis and side (inspection.bbox_deltas_mm), the worst one with the STL vertex and the native point, the face and component there and the likely cause (details.location: NATIVE_EXTENT_SUSPECT, STL_BEYOND_NATIVE_EXTENT or STL_SHORT_OF_NATIVE_EXTENT). Native geometry is never repaired. Likeness, native parameter cycles, clearances, self-intersections and print-process readiness remain separate checks.",
    "inspection": "inspect_model(document_path, expected_revision, components=None, sections=None, precision=summary|delivery, body_pairs=None, printability=None). Extents are exact in every precision (IBody2.GetExtremePoint checked against the body's tessellation, an extreme it missed is climbed on its face: bbox_method GetExtremePoint+tessellation, bbox_uncertainty_mm, extent_disagreements), the same numbers as get_model_context and the edit answer. printability=true or {min_wall_mm: 1.2, up: 'Y', contact_tolerance_mm: 0, accept: [...]} measures the built bodies: support {stable, margin_mm (distance of the centre of mass from the footprint edge, negative outside), tip_angle_deg, contact_area_mm2, resting_bodies, near_resting_bodies [{body, gap_mm}] (bodies up to 2 mm above the plate that do not count), resting_within_tolerance} for the assembled model standing on its lowest faces; contact_tolerance_mm counts every vertex that close to the plate, so a body touching it with an edge or kept a print clearance above it joins the footprint. walls [{body, min_thickness_mm, at_mm, thin_area_mm2, thin_spots: [{at_mm, thickness_mm, area_mm2, facing_cos}], accepted_spots, sharp_edge_area_mm2, sharpest_edge, passed}]. A wall is where the far surface normal (B-rep normal at the hit point) is within 35 degrees of parallel and the sample is at least 0.1 mm from a face edge; wedges at edges are only counted in sharp_edge_area_mm2. accept: [{body | component | bbox: [[x,y,z],[x,y,z]], min_mm, label}] allows thin places meant to be thin (decorative relief): spots at least min_mm thick in that scope move to accepted_spots and do not fail; a component scope is its drafted extent. passed=false needs a thin place two walls wide, or a smaller one under half the wall; passed=null marks lesser thin places: read thin_spots. No images or CAD entities. precision=delivery adds native kernel (Check3) and feature health; it is cached per revision beside the part (delivery_check.cache hit/partial/miss) and export_model reuses it; after an edit only bodies whose geometry changed are checked by the kernel again. body_pairs is an optional batch of up to eight queries; see body_pairs for exact references, limits and tri-state acceptance.",
    "body_pairs": "inspect_model(..., body_pairs=[{'id':'fit','a':{'component':'Socket'},'b':{'body':'Insert'},'min_clearance_mm':.20,'max_clearance_mm':.30}]). Each endpoint names exactly one existing body or an unconsumed single-body component; multiple-body components need an explicit body. Pairs are independent of the components framing filter. Measures global boundary_distance_mm and intersection_volume_mm3 on real native solids, without selecting entities or creating features. OVERLAP includes containment and coincident solids, even when surface distance is positive; clearance_mm is then zero. SEPARATED or CONTACT_OR_NEAR requires successful distance and Boolean evidence. CONTACT_OR_NEAR uses a reported 1e-5 mm numeric threshold, not a manufacturing tolerance or proof of bonded support. Any unknown measurement preserves null fields and structured errors; clearance_check.passed is true/false/null. Top-level tool success means the inspection returned, not that every criterion passed. Optional min/max bounds test the global minimum clearance, not maximum local separation or uniform mating fit. Any positive intersection volume fails a clearance criterion, even when clearance_mm is zero and the numeric bounds include zero. For intentional overlaps, omit clearance bounds and inspect relation and intersection_volume_mm3. Operations2 uses only temporary copies, checks kernel/error/volume, and disambiguates empty near-contact intersections with a cut. No mesh fallback, measurement rounding or geometry repair. Thin walls, self-intersections, local clearances and print readiness are separate checks.",
    "working_view": "Shape construction frames each completed component automatically; create finishes with the whole model, edit frames changed live bodies. Camera failures are warnings, not geometry rollback. observe_model restores this working camera after capture. Expert/raw edits use zoom_to before a local edit and after an extent change; sketch tools already fit automatically.",
    "workflow": "Recommended order; every step is one tool call. (1) get_model_context. (2) model_api_lookup('all'). (3) Decide volume families from the references: a Front/Right pair explains volume better than many local measurements. (4) Write the whole program with a few named parameters and draft it: execute_model_code(mode='analyze', code=..., draft_views=['front','right']) costs milliseconds and returns predicted extents per body, silhouette images and warnings about a tube that bends too tightly or a surface patch mask that is too wide; nothing is built. (5) With reference images run compare_reference(image_path, view, code=..., height_mm=<real height>) for each orthographic view: it returns IoU and a level table of left/right extents with deviations in mm, worst first, and an overlay image. Fix reliable proportion mismatches. If a mismatch follows a documented draft limitation (estimated bodies or unsupported cuts), record it and verify it natively after building. Do not loosen tolerance to pass the draft; keep the agreed tolerance for the final native check. (6) Build once: mode='create' with a new absolute output_path (minutes; a RUNNING answer is collected with wait_operation). (7) Look at the returned native views and warnings; correct with mode='edit' and patch=[{old,new}], batching related changes because every edit costs a full native rebuild; analyze with document_path and patch previews the rebuild plan and the new draft. mode='revert' restores the state before the last edit. (8) Check fits numerically: inspect_model(body_pairs=[...]) for clearances, precision='delivery' for exact extents and kernel health, printability=true for support (stable, margin_mm, tip_angle_deg) and the thinnest wall per body. (9) Before delivery repeat compare_reference(document_path=..., source='native') per approved view and report the table (element or level, reference, model, deviation); report a size that differs between two views instead of averaging it. (10) export_model to a new directory (replace=true to republish). With a 3D reference (STL/OBJ/PLY) measure it with probe_reference (render, sections, height_map, fit) before modelling a detail, and after building run compare_mesh: its findings (turned faces, missing details, moved creases) show what distances hide (topic mesh_reference). Do not create probe parts to learn extents or proportions: the draft answers that. Do not judge likeness from screenshots alone.",
    "pitfalls": "Known behaviour that costs a probe part when unknown. (1) sectioned_solid with three or more sections is ONE smooth loft: it bulges between sections; use spans='linear' for ruled spans, or revolve for round straight segments. (2) A consumed component (input of combine, place, fillet, chamfer, mask of surface_patch) has no body: inspect_model and observe_model address the resulting component; get_model_context(components=[name]) shows consumed_by. (3) Faces: a two-point tube is an analytic cylinder; a tube through three or more points, a guided ellipsoid and equation-curve profiles produce B-spline faces; rounded_prism corners smaller than the full round are B-spline strips, the full round (slot) is cylindrical. (4) place rotates about world X, then Y, then Z around the origin, then translates; a primitive that only needs another direction should use axis= instead (rounded_prism, revolve, dome, sectioned_solid). (5) The standard Right view looks from +X toward -X; Front looks from +Z; Left from -X. (6) get_model_context, inspect_model, observe_model and export_model report the same extents: IBody2.GetExtremePoint checked against the tessellation of the same body (bbox_method GetExtremePoint+tessellation, bbox_uncertainty_mm). GetExtremePoint alone can miss an extreme next to a trim or groove edge by tenths of a millimetre; NATIVE_EXTENT_DISAGREES (create/edit) and extent_corrections (get_model_context) say where, and the boxes already carry the corrected value. (7) Every edit costs a full native rebuild (about 15-20 s on a 300-component, 1200-feature part) plus checks of a few seconds; the first edit after a server start also plans the recipes once (about 7 s). observe=false (or []) skips the views and the camera framing, 30-60 s on such a part. Batch related changes into one patch. (8) An operation longer than one call returns status RUNNING: collect it with wait_operation, do not retry. (9) Driven placements cannot start at zero: use a literal 0 for a fixed axis. (10) SolidWorks cannot open two documents with the same file name: give probe parts distinct names. (11) SolidWorks picks loft connectors on screen: the compiler turns and frames the camera while it selects the sections of sectioned_solid and variable_tube, then restores it. (12) Repeat a body with model.pattern (one native feature) instead of a loop of placed copies; for a peg and socket, flush insert, hinge, collar or hollow cup start from model_api_lookup('templates'). (13) A tube path must bend more gently than the tube is thick: tangents at interior points are half the chord between their neighbours, so a short segment next to a long one turns sharply. analyze, create and edit warn with TUBE_BEND_TOO_TIGHT (min_bend_radius_mm, tube_radius_mm, between_points); such a sweep may build and then fail when a parameter scales the model. Start a tube that must seat on a flat face with two points in line with the face normal, well apart. (14) surface_patch with a mask almost as wide as its curved host leaves slivers where the mask walls leave the surface at a shallow angle, and pocket and insert both end at the back plane of the mask: keep the mask under about 0.7 of the host radius, or build a wrapped inlay as a ring intersected with a sector (template curved_inlay). (15) The draft subtracts a plain box that covers one whole side of its target and clips intersections to a box mask exactly; other cuts, patches and masks stay listed in estimated. A straight cone that the native silhouette shows as an hourglass is a twisted loft: report it. (16) A create that failed leaves no file: the same call can be repeated as it is. An identical edit that failed is answered from its receipt (message starts with Not executed again); change the program or pass a new idempotency_key to run it once more. After mode=revert the same edit runs again.",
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
    },
    "unsupported": ["parameter_driven_face_anchor_direction", "native_tangent_anchor_frame", "face_anchor_as_numeric_point_or_arbitrary_placement", "exact_parameter_driven_ellipsoid_aspect", "parameter_removal_or_unit_change", "automatic_external_feature_rebase"],
    "example": (
        "H = model.parameter('H', 100)\n"
        "body = model.sectioned_solid('Housing', [(0, .18*H, .14*H), (.5*H, .24*H, .17*H)])\n"
        "pipe = model.tube('Pipe', [(0,.5*H,0), (0,.7*H,0), (.2*H,.85*H,.1*H)], .04*H)\n"
        "model.dome('Cap', radius=.24*H, height=.12*H, center=(0,.5*H,0))\n"),
}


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
    'INVENTORY_MATCH) saves the part first and says so in auto_saved. STALE_REVISION carries current_revision '
    'and document_dirty; DOCUMENT_DIRTY names the reason (FEATURE_INVENTORY_CHANGED, NO_PROGRAM_RECORD) and '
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
    'purpose. section_reference(document_path, reference_mesh, plane={axis, offset_mm} | {origin, normal}) cuts '
    'both with one plane: distances of each section from the other and an overlay. compare_reference accepts a '
    'reference mesh as image_path and renders its silhouette itself, in model coordinates.')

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
    'NEAR_COINCIDENT_CUT. After a build: NATIVE_BODY_INVALID (every kernel fault with its code, entity, point, '
    'owning and neighbouring components and the plane they meet in), NATIVE_EXTENT_DISAGREES (GetExtremePoint '
    'missed an extreme; the answer already carries the corrected extents), NATIVE_EXTENT_ASYMMETRIC, '
    'DRAFT_NATIVE_EXTENT_MISMATCH, SOLIDWORKS_MEMORY_HIGH.')
API['preview'] = (
    "execute_model_code(mode='preview', components=[names], code=... | code_path=... | document_path=...[, patch]) "
    'builds the components and everything they are built from in a new unsaved part, checks every body with the '
    'kernel (faults with places), measures exact extents and the time per component (timings_ms.components), '
    'closes the part without saving and activates the previous document again: one loft, rim or fillet in '
    'seconds instead of a full build. status PREVIEW_BUILT, PREVIEW_INVALID_BODY or PREVIEW_FAILED (error names '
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
    'sections.at), height_map (zone + direction: heights, slopes, base plane, RECESS/BUMP with extent and depth, '
    'values at points), feature_lines, fit (plane, sphere, cylinder, cone, torus: parameters, rms, best), '
    'components and symmetry. Measure a detail there before modelling it instead of guessing from images.')
API['appearance'] = (
    'Colours are not geometry: changing them rebuilds nothing and leaves the program hash. In the program, '
    'model.appearance(target, rgb, surface_kind=None, bbox=None, transparency=None) colours the faces a component '
    'made (rgb (r, g, b) 0-255 or "#rrggbb"; surface_kind plane|cylinder|cone|sphere|torus|bspline and bbox narrow '
    'the faces); rules are re-applied after every create and edit and mirrored bodies copy the mirror-image face. '
    'On a built part expert_tools set_face_colors(rules=[{rgb, component | body | feature, surface_kind, bbox}]) '
    'and set_body_color(colors={body: rgb}) colour many faces or bodies in one call. export_model(appearance=true) writes '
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
    '(commit headroom, absolute, share_of_physical, growth_since_start, growth_this_build). With '
    'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB set, a create or edit first restarts SolidWorks when it holds more '
    '(SOLIDWORKS_AUTO_RESTARTED in warnings); parts are saved after every mutation, so nothing is lost.')
API['pitfalls'] += (
    ' (18) Inputs of a union that overlap and also touch in one plane (a step face on a disc face, a disc edge '
    'in the plane of a lip) give NATIVE_BODY_INVALID: COPLANAR_UNION_CONTACT predicts it in analyze. (19) A smooth '
    "loft fails natively where its radii change faster than about 10 mm per mm: LOFT_STEEP_SECTIONS; spans='auto' "
    "splits it there. (20) Cut by an inclined plane with model.plane_cut instead of a rotated prism helper.")

HISTORY_DEPTH = 3     # Saved states kept per part for mode="revert".
# Highlighted faces: a yellow that no body colour of the palette is close to.
HIGHLIGHT_RGB = (255, 214, 0)


def history_directory(path):
    return path.parent / '.solidworks-mcp-history' / path.stem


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


def memory_warning(warnings):
    """Tell the caller before SolidWorks runs out of committed memory; returns the memory state.

    The state travels with every mutation answer (memory): SolidWorks memory, its growth since the
    session started and during the last rebuild, and the thresholds.
    """
    try:
        from .session_identity import solidworks_memory
        state = solidworks_memory()
        if state and state.get('warning'):
            warnings.append({'code': state['warning'], **{k: v for k, v in state.items() if k != 'warning'}})
        return state
    except Exception:
        return None


DEFAULT_AUTO_RESTART_GB = '10'


def prepare_build_memory(automation):
    """Before a create or edit: mark SolidWorks memory, and restart SolidWorks between builds when it
    holds more than SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB (default 10 GB; 0 or off disables it).
    Returns an info warning or None.

    SolidWorks keeps about 2 GB per large build (15.9 GB seen after a session of builds). Parts are
    saved after every mutation and edits require a clean part, so the restart loses nothing; the
    edit reopens its document afterwards. Unsaved documents of the user stop the restart.
    """
    try:
        from .session_identity import mark_memory, solidworks_memory
        limit = os.environ.get('SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB', DEFAULT_AUTO_RESTART_GB).strip().lower()
        if limit in {'', '0', 'off', 'none', 'false'}:
            limit = None
        result = None
        if limit:
            state = solidworks_memory() or {}
            if float(state.get('solidworks_private_gb') or 0) > float(limit):
                restarted = automation.restart_solidworks(discard_unsaved=False)
                result = {'code': 'SOLIDWORKS_AUTO_RESTARTED', 'before_gb': state.get('solidworks_private_gb'),
                          'limit_gb': float(limit), 'restarted': bool(restarted.get('success')),
                          **({'message': restarted.get('message')} if not restarted.get('success') else {})}
        mark_memory()
        return result
    except Exception as exc:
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
        return path.read_text(encoding='utf-8-sig')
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


def body_health_warnings(automation, doc, native, names=None):
    """A body the kernel rejects cannot be exported: say so with the mutation, not at delivery.

    Every fault (up to 20 a body) carries its kernel code, entity kind, point and the components
    that meet there; the action names them and the plane they touch in. names limits the check.
    """
    try:
        from .model_inspection import kernel_faults, fault_action
        with command_scope(automation.app):
            faulty = kernel_faults(automation, doc, native.get('ownership'), names=names)
    except Exception:
        return []
    return [{'code': 'NATIVE_BODY_INVALID', **item, 'action': fault_action(item)} for item in faulty]


DRAFT_MISMATCH_MM = .1        # Draft and native extents of an exact draft body differ by more: warn.
SYMMETRY_DRAFT_MM = 1e-3      # A draft body symmetric about X = 0 within this...
SYMMETRY_NATIVE_MM = .01      # ...whose native |min X| and |max X| differ by more is reported.


def draft_for_checks(program, budget=20.):
    """Draft solids of a compiled program for the checks of a native answer; None when unavailable."""
    if not program:
        return None
    try:
        from ..shape_draft import draft_components
        return draft_components(program, time_budget=budget)
    except Exception:
        return None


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
    owners = feature_owners((native or {}).get('ownership'))
    warnings = []
    for item in (body_state or {}).get('extent_disagreements') or []:
        if float(item.get('delta_mm') or 0.) <= EXTENT_WARNING_MM:
            continue
        component = owners.get(item.get('feature'), item.get('feature'))
        warnings.append({
            'code': 'NATIVE_EXTENT_DISAGREES', 'body': item.get('body'), 'axis': item['axis'], 'side': item['side'],
            'native_mm': item['native'], 'corrected_mm': item['value'], 'delta_mm': item['delta_mm'],
            'native_point': item.get('native_point'), 'corrected_point': item.get('point'),
            'face_index': item.get('face_index'), **({'component': component} if component else {}),
            'action': (f"IBody2.GetExtremePoint gave {item['axis']} {item['side']} {item['native']:g}, the body's "
                       f"tessellation reaches {item['value']:g}: the extents in this answer, inspect_model and "
                       'export_model use the corrected value; nothing to change in the program')})
    boxes = {body['name']: body['bbox'] for body in (body_state or {}).get('bodies') or [] if body.get('bbox')}
    if drafted is None or not program or not boxes:
        return warnings
    try:
        from ..shape_draft import item_bounds
        components = (native or {}).get('components') or {}
        smooth = _smooth_components(program)
        for name, item in drafted.items():
            if item.get('consumed_by') is not None or item.get('estimated'):
                continue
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
                    if outward < -DRAFT_MISMATCH_MM or (outward > DRAFT_MISMATCH_MM and name not in smooth):
                        sides.append({'axis': 'XYZ'[i], 'side': side, 'native_mm': round(value, 4),
                                      'draft_mm': round(predicted, 4), 'delta_mm': round(value - predicted, 4)})
            if sides:
                warnings.append({
                    'code': 'DRAFT_NATIVE_EXTENT_MISMATCH', 'component': name, 'bodies': names, 'sides': sides[:6],
                    'action': ('the built body and its exact draft differ by more than 0.1 mm: a native feature '
                               'did not build as drafted (a cut stopped short, a Boolean kept or lost a piece) or a '
                               'native extent is wrong; look at these sides before export')})
            if (abs(draft_low[0] + draft_high[0]) <= SYMMETRY_DRAFT_MM and
                    abs(abs(low[0]) - abs(high[0])) > SYMMETRY_NATIVE_MM):
                warnings.append({
                    'code': 'NATIVE_EXTENT_ASYMMETRIC', 'component': name, 'bodies': names,
                    'native_x_mm': [round(low[0], 4), round(high[0], 4)],
                    'draft_x_mm': [round(draft_low[0], 4), round(draft_high[0], 4)],
                    'action': ('the draft is symmetric about X = 0 but the built body is not: one side lost or '
                               'gained material natively, or a native extent is wrong; compare both sides')})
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
        elif node['kind'] in {'rounded_prism', 'prism'}:
            # Prisms saved as extrusions keep their native features.
            recipes[node['id']] = geometry.get('recipe', 'prism_extrude_v1')
    return recipes


def edited_program(record, code, patch, parameters, current_values):
    """Compile the requested revision of an embedded program.

    current_values is a callable: native parameter values are read only when needed.

    code replaces the program and takes its own parameter defaults. A patch or
    a parameter-only edit keeps the current native values, except where the
    patch itself changes a declared default.
    """
    source = record['source']
    if patch is not None:
        code = apply_patch(source, patch)
        defaults = {k: v['default'] for k, v in run_program(code)['parameters'].items()}
        stored = {k: v['default'] for k, v in record['program']['parameters'].items()}
        keep = {k: v for k, v in current_values().items() if k in defaults and defaults[k] == stored.get(k)}
        parameters = {**keep, **(parameters or {})}
    elif code is None:
        code = source
        parameters = {**current_values(), **(parameters or {})}
    program = run_program(code, parameters, recipe_versions=stored_recipes(record))
    return code, program, changed_line_count(source, code) if isinstance(source, str) else None


def edit_plan(reconcile):
    return {'would_rebuild': [n for n in reconcile['build'] if n not in reconcile['added']],
            'would_add': reconcile['added'], 'would_remove': reconcile['deleted'],
            'preserved_count': len(reconcile['preserve']),
            'added_parameters': reconcile['added_parameters'],
            'edit_strategy': ('dependency_reconcile' if reconcile['remove'] or reconcile['build'] or
                              reconcile['added_parameters'] else 'definition_update')}


def cheatsheet():
    """About 3 KB: every constructor signature, the enum values and the sandbox rules."""
    signatures = {}
    for name, text in API['constructors'].items():
        head = text.split(' -> ')[0].split(';')[0].strip()
        signatures[name.removeprefix('model.')] = head[:140]
    return {'unit': 'mm, Y up, X width, Z depth; angles of frame/place in radians',
            'constructors': signatures,
            'values': {'combine.operation': 'union|difference|intersection', 'axis': 'X|Y|Z (dome: also -X|-Y|-Z)',
                       'mirror.plane': 'Right (X=0)|Top (Y=0)|Front (Z=0)', 'spans': 'smooth|linear|auto',
                       'edges': "'all' | {'planar_loop': {'axis', 'side': min|max}} | {'between': [A, B]} | "
                                "{'faces_between': [A, B]} (fillet)"},
            'sandbox': 'no imports/classes/with; for/while/def/lambda ok; 50000 executed lines and while iterations; range <= 10000; '
                       'names starting with _ reserved; math: sin cos sqrt tan hypot radians degrees follow '
                       'parameters, atan atan2 asin acos floor ceil exp log take numbers',
            'more': "model_api_lookup('pitfalls'), ('workflow'), ('examples'), ('templates'), ('all')"}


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
                    'hint': "topic='cheatsheet' is a 3 KB summary; topic='all' returns every topic in one call; "
                            "read 'pitfalls' before the first model"}
        elif topic == "all":
            data = {**api, 'templates': {**INDEX, 'usage': "model_api_lookup('template:<name>') returns the code"}}
        elif topic in api:
            data = {topic: api[topic]}
        elif 'model.'+topic.removeprefix('model.') in API['constructors']:
            name = 'model.'+topic.removeprefix('model.')
            data = {name: API['constructors'][name]}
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

    def get_model_context(self, include_source=False, check_edit_compatibility=False, source_path=None):
        if not self.is_connected:
            result = self.connect()
            if not result.get("success"):
                return result
        with command_scope(self.app):
            result = self._read_model_context(include_source, check_edit_compatibility)
        embedded = (result.get('data') or {}).pop('_embedded_source', None) if isinstance(result, dict) else None
        if source_path is not None and result.get('success'):
            try:
                result['data'].update(write_source(result['data'], source_path, embedded))
            except ProgramError as exc:
                return self._error(exc.code, str(exc), details=exc.details)
        return result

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
        data['memory'] = solidworks_memory()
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
            data["body_state"] = self._shape_body_state()
            record = read_record(doc) if str(self._get_doc_path(doc)).lower().endswith('.sldprt') else None
            # Backward-compatible capability flag, not a compatibility certificate.
            data['document_editable'] = record is not None
            data['document_editable_meaning'] = 'embedded_program_available'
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
                      cameras=None, fit='model', color_by='none', highlight=None):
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
            chosen = views
            if cameras:
                chosen = list(views or []) + list(cameras)
            data = observe(self, directory, document_path, expected_revision, components, chosen, width,
                           sections, flat, overwrite)
            if fit == 'content':
                for frame in data.get('images') or []:
                    crop_to_content(frame)
            if color_by == 'body' or highlight:
                data['images'] = list(data.get('images') or []) + self._colored_views(
                    data, document_path, chosen, width, color_by == 'body', highlight or [])
            return self._result(True, 'Revision-checked native model observation', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'OBSERVATION_FAILED'), str(exc),
                               details=getattr(exc, 'details', {}))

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
                    for index, face in enumerate(com_get(body, 'GetFaces') or []):
                        try:
                            feature = com_get(typed(face, 'IFace2'), 'GetFeature')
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
            image = render_colored(triangles, colors, direction, up, width, labels[:24])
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
                      body_pairs=None, printability=None):
        from .model_inspection import inspect_model
        try:
            return self._result(True,'Native model inspection',data=inspect_model(
                self,document_path,expected_revision,components,sections,precision,body_pairs,printability))
        except Exception as exc:
            return self._error(getattr(exc,'code','INSPECTION_FAILED'),str(exc),details=getattr(exc,'details',{}))

    def export_model(self, document_path, expected_revision, directory, expected_bodies=None, deviation_mm=.02,
                     mesh_cleanup='none', diagnostics_directory=None, replace=False, appearance=False):
        from .model_delivery import export_model
        try:
            return self._result(True,'Validated files published',data=export_model(
                self,document_path,expected_revision,directory,expected_bodies,deviation_mm,mesh_cleanup,
                diagnostics_directory,replace,appearance))
        except Exception as exc:
            details = getattr(exc,'details',{})
            return self._error(getattr(exc,'code','EXPORT_FAILED'),str(exc),details=details,
                               stage=details.get('stage','export'),
                               com_hresult=details.get('com_hresult',getattr(exc,'hresult',None)))

    def compare_mesh(self, document_path, reference_mesh, expected_revision=None, transform=None, align='none',
                     tolerance_mm=.3, bodies=None, exclude=None, views=None, directory=None,
                     sample_spacing_mm=None, max_clusters=None, include=None, visible_only=False,
                     ignore_interfaces=False, metrics=None, normal_threshold_deg=8., crease_angle_deg=25.,
                     crease_step_mm=None, accept=None, sections=None, baseline=None, feature_images=None):
        """Deviation of the built bodies from a reference 3D mesh, both ways, in clusters.

        Beyond distances: surface orientation, crease lines and sub-tolerance offsets (findings),
        accepted zones and the change against an earlier run (baseline).
        """
        from .mesh_reference import compare_mesh
        try:
            data = compare_mesh(self, document_path, reference_mesh, expected_revision, transform, align,
                                tolerance_mm, bodies, exclude, views, directory, sample_spacing_mm, max_clusters,
                                include, visible_only, ignore_interfaces, metrics, normal_threshold_deg,
                                crease_angle_deg, crease_step_mm, accept, sections, baseline, feature_images)
            return self._result(True, 'Built bodies compared with the reference mesh', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'MESH_COMPARISON_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)})

    def probe_reference(self, reference_mesh, mode, transform=None, zone=None, views=None, cameras=None, size=900,
                        sections=None, direction=None, step_mm=None, points=None, threshold_mm=None,
                        crease_angle_deg=25., max_lines=20, fit=None, inlier_mm=None, limit=30, axes=None,
                        directory=None, image=None, document_path=None, expected_revision=None, bodies=None):
        """Numbers and images of the reference mesh itself; the model beside it only for render."""
        from ..reference_probe import probe_reference
        try:
            model = revision = None
            if document_path is not None:
                if mode != 'render':
                    raise ProgramError('INVALID_ARGUMENT', 'document_path (the model beside the reference) applies '
                                                           'to mode=render only')
                from .mesh_reference import _target, capture
                doc, record, revision = _target(self, document_path, expected_revision)
                model = capture(self, doc, revision, bodies)['triangles']
                if directory is None:
                    directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
            data = probe_reference(reference_mesh, mode, transform=transform, zone=zone, views=views, cameras=cameras,
                                   size=size, sections=sections, direction=direction, step_mm=step_mm, points=points,
                                   threshold_mm=threshold_mm, crease_angle_deg=crease_angle_deg, max_lines=max_lines,
                                   fit=fit, inlier_mm=inlier_mm, limit=limit, axes=axes, directory=directory,
                                   image=image, model_triangles=model)
            if document_path is not None:
                data.update(document_path=document_path, revision=revision)
            return self._result(True, 'Reference mesh probed', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'PROBE_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)})

    def section_reference(self, document_path, reference_mesh, plane, expected_revision=None, transform=None,
                          bodies=None, directory=None):
        """One plane section of the built bodies and of the reference mesh, in common coordinates."""
        from .mesh_reference import section_reference
        try:
            data = section_reference(self, document_path, reference_mesh, plane, expected_revision, transform,
                                     bodies, directory)
            return self._result(True, 'Section of the built bodies and the reference mesh', data=data)
        except Exception as exc:
            return self._error(getattr(exc, 'code', 'SECTION_FAILED'), str(exc),
                               details={**getattr(exc, 'details', {}), **failure_trace(exc)})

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

    def compare_reference(self, image_path, view='front', code=None, parameters=None, document_path=None,
                          height_mm=None, levels=24, tolerance_mm=1.5, align='bbox', background=None,
                          threshold=32, directory=None, source='draft', transform=None):
        """Compare the silhouette of a program or a saved part with a reference image or mesh.

        source='draft' predicts the silhouette from the program without COM;
        source='native' tessellates the bodies of the open saved part. A reference mesh
        (.stl/.obj/...) is rendered in the view by the server, in model coordinates after
        transform, so no alignment or height is needed.
        """
        from ..reference_compare import compare_reference
        from ..shape_draft import draft_components
        try:
            if source not in {'draft', 'native'}:
                raise ProgramError('INVALID_ARGUMENT', "source is 'draft' or 'native'")
            if (code is None) == (document_path is None):
                raise ProgramError('INVALID_ARGUMENT', 'Pass either code or document_path')
            frames = None
            from ..mesh_compare import is_mesh_path
            if is_mesh_path(image_path):
                image_path, frames = self._mesh_reference_image(image_path, view, transform, directory,
                                                                document_path)
            elif transform is not None:
                raise ProgramError('INVALID_ARGUMENT', 'transform applies to a reference mesh only')
            if source == 'native':
                return self._compare_native(image_path, view, document_path, parameters, height_mm, levels,
                                            tolerance_mm, align, background, threshold, directory, frames)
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
                        align, background, threshold, directory, frames=None):
        """Silhouette of the bodies as built: cuts, patches and anchored features included."""
        from ..mesh_checks import MeshSilhouette
        from ..reference_compare import compare_reference
        from .native_mesh import document_meshes
        from .shape_observation import activate_target, canonical_path, document_revision
        import numpy as np
        if document_path is None or parameters:
            raise ProgramError('INVALID_ARGUMENT',
                "source='native' compares the saved part at document_path as built; parameters are not applied")
        if not Path(document_path).is_absolute():
            raise ProgramError('INVALID_PATH', 'document_path must be absolute')
        activated = activate_target(self, document_path)
        doc, error = self.get_active_doc()
        if error or canonical_path(self._get_doc_path(doc)) != canonical_path(document_path):
            raise ProgramError('DOCUMENT_MISMATCH', 'The requested part could not be activated')
        with read_scope(self):
            record = read_record(doc)
            revision = document_revision(doc, record)
            from .native_mesh import mesh_cache_key
            meshes = document_meshes(self, doc, cache_key=mesh_cache_key(doc, revision))
        if directory is None:
            directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
        data = compare_reference(image_path, MeshSilhouette(np.vstack(list(meshes.values()))), view, height_mm,
                                 levels, tolerance_mm, align, background, threshold, directory, frames)
        data.update(document_path=document_path, revision=revision,
                    bodies=list(meshes), triangles=int(sum(len(m) for m in meshes.values())),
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
        warnings = []
        draft, images = self._draft(program, draft_views, draft_components, draft_directory, warnings)
        warnings, accepted = finalize_warnings(warnings, program, accept_warnings, record.get('warning_ids'))
        data = {'status': 'PROGRAM_VALIDATED', **program, **component_budget(program),
                'document': str(path), 'plan': edit_plan(reconcile),
                'changed_source_lines': changed, 'patch_applied': patch is not None,
                'source_sha256': source_sha256(new_code),
                'embedded_source_sha256': source_sha256(record.get('source')),
                'draft': draft, 'images': images, 'warnings': warnings,
                **({'accepted_warnings': accepted} if accepted else {}),
                **({'code_path': code_path} if code_path else {})}
        if code is not None or patch is not None:
            from .shape_working_view import changed_components
            data['source_diff'] = source_diff(record.get('source'), new_code)
            data['changed_components'] = changed_components(record['program'], program)
        return self._result(True, 'Edit plan computed without CAD mutation', data=data)

    def execute_model_code(self, code=None, mode="analyze", output_path=None,
                           parameters=None, observe=True, document_path=None,
                           expected_revision=None, patch=None, draft_views=None,
                           draft_components=None, draft_directory=None, code_path=None,
                           accept_warnings=None, components=None, observe_views=None, observe_cameras=None,
                           validation='full'):
        started = time.monotonic()
        committed_document = None
        program = None
        execution = {'native_mutation_started':False, 'source_preserved':None, 'phase':'preflight'}
        if observe_views is not None or observe_cameras is not None:
            # Chosen views replace the default three; observe=false still turns views off.
            chosen = list(observe_views or []) + list(observe_cameras or [])
            observe = chosen if observe is not False and chosen else observe
        if validation not in {'full', 'fast'}:
            return self._error('INVALID_ARGUMENT', 'validation is full or fast')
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
            from ..shape_warnings import validate_accept
            validate_accept(accept_warnings)
            if components is not None and mode != 'preview':
                raise ProgramError('INVALID_ARGUMENT', 'components selects what mode=preview builds')
            if mode == 'revert':
                if code is not None or patch is not None or parameters or output_path:
                    raise ProgramError('INVALID_ARGUMENT', 'revert takes only document_path and expected_revision')
                return self._revert_shape_program(document_path, expected_revision, observe, execution)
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
            plan_recipes(program,{k:f'D{i+1}@ShapeParameters' for i,k in enumerate(program['parameters'])})
            if mode == "analyze":
                warnings = []
                draft, images = self._draft(program, draft_views, draft_components, draft_directory, warnings)
                warnings, accepted = finalize_warnings(warnings, program, accept_warnings)
                return self._result(True, "Shape program compiled without CAD mutation",
                                    data={"status": "PROGRAM_VALIDATED", **program, **component_budget(program),
                                          "source_sha256": source_sha256(code),
                                          **({'code_path': code_path} if code_path else {}),
                                          **({'accepted_warnings': accepted} if accepted else {}),
                                          "draft": draft, "images": images, "warnings": warnings})
            path = Path(output_path or "")
            if not path.is_absolute() or path.suffix.lower() != ".sldprt":
                raise ProgramError("INVALID_PATH", "create requires a new absolute .SLDPRT output_path")
            if path.exists() or path.with_suffix(".shape.json").exists():
                raise ProgramError("OUTPUT_EXISTS", "Choose a new output path; existing files are preserved")
            if not self.is_connected:
                connected = self.connect()
                if not connected.get("success"):
                    return connected
            blocked = self.ui_preflight("execute_model_code", {}, mutating=True)
            if blocked:
                return blocked
            restart_note = prepare_build_memory(self)
            expect_progress(self._runtime, None, 'create')
            execution.update(native_mutation_started=True, phase='create')
            phase(timer, 'native_create')
            made = self.create_new_part()
            if not made.get("success"):
                return made
            doc = self.app.ActiveDoc
            title = self._get_doc_title(doc)
            compiler = ParametricCompiler(self, doc)
            try:
                with command_scope(self.app), build_scope(doc):
                    native = compiler.compile(program, timer=timer)
                    native['document']=str(path)
                    native['program_hash']=program['program_hash']
                    record={'schema_version':2,'model_id':uuid.uuid4().hex,'revision':uuid.uuid4().hex,
                            'program':program,'native':native,'source':code}
                    phase(timer, 'record')
                    write_record(doc,record)
                    if program.get('appearances'):
                        phase(timer, 'appearance')
                        from .appearance import apply_program_appearance
                        execution['appearance'] = apply_program_appearance(self, doc, record)
                if self._get_doc_title(self.app.ActiveDoc) != self._get_doc_title(doc):
                    raise ProgramError("DOCUMENT_CHANGED", "The active document changed during compilation")
                phase(timer, 'save')
                saved = self.save_document(str(path))
                if not saved.get("success"):
                    raise ProgramError("SAVE_FAILED", saved.get("message", "Cannot save native part"))
                if not path.is_file() or path.stat().st_size == 0:
                    raise ProgramError("SAVE_FAILED", "Native output file is missing")
                committed_document = str(path)
                release_undo(doc)
            except Exception:
                # The compiler owns only this newly-created document. Never
                # delete features in a pre-existing user's part during recovery.
                try:
                    self.app.CloseDoc(self._get_doc_title(doc) or title)
                except Exception:
                    pass
                raise
            native["document"] = str(path)
            native["program_hash"] = program["program_hash"]
            frames = []
            phase(timer, 'checks')
            drafted = draft_for_checks(program)
            warnings = program_warnings(program, drafted)
            warnings.extend(body_health_warnings(self, doc, native))
            memory = memory_warning(warnings)
            if restart_note:
                warnings.append(restart_note)
            from ..shape_warnings import ids as warning_ids
            phase(timer, 'sidecar')
            atomic_json_write(str(path.with_suffix(".shape.json")), {
                **record,'native_file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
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
            if compiler.component_timings:
                timings['components'] = dict(compiler.component_timings)
            record_timings(path, 'create', timings)
            return self._result(True, "Native shape program created",
                                data={**self._public_shape_native(native),
                                      'revision':revision, 'timings_ms': timings,
                                      "native_mutation_started": True,
                                      "source_sha256": source_sha256(code),
                                      **({'code_path': code_path} if code_path else {}),
                                      **({'accepted_warnings': accepted} if accepted else {}),
                                      **({'memory': memory} if memory else {}),
                                      **({'appearance': execution['appearance']}
                                         if execution.get('appearance') else {}),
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

    def _revert_shape_program(self, document_path, expected_revision, observe, execution):
        """Restore the saved state before the last committed edit; no native rebuild."""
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
        if not entries:
            raise ProgramError('NO_HISTORY', 'No earlier state of this part is kept; history holds the last '
                               f'{HISTORY_DEPTH} edits made by this server')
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
            self.app.CloseDoc(self._get_doc_title(doc))
            shutil.copyfile(entry, path)
            atomic_json_write(str(current_sidecar), previous)
            opened = self.open_document(str(path))
            if not opened.get('success'):
                raise ProgramError('REVERT_FAILED', opened.get('message', 'Cannot open the restored part'))
            doc = self.app.ActiveDoc
            restored_record = read_record(doc)
            if not restored_record or restored_record.get('revision') != previous.get('revision'):
                raise ProgramError('REVERT_FAILED', 'The restored part does not carry the expected program revision')
        except Exception as exc:
            restored = False
            try:
                try: self.app.CloseDoc(path.name)
                except Exception: pass
                shutil.copyfile(safety, path)
                if sidecar_bytes is not None:
                    current_sidecar.write_bytes(sidecar_bytes)
                reopened = self.open_document(str(path))
                restored = bool(reopened.get('success') and hashlib.sha256(path.read_bytes()).hexdigest() == checksum)
            except Exception:
                pass
            return self._error(getattr(exc, 'code', 'REVERT_FAILED'), str(exc), document_restored=restored,
                               details={**getattr(exc, 'details', {}), **execution, 'source_preserved': restored,
                                        'native_file_preserved': restored, 'checkpoint': str(safety),
                                        'timings_ms': timer.result(), **failure_trace(exc)})
        # The restored entry is consumed: a second revert goes one edit further back.
        for stale in (entry, entry.with_suffix('.shape.json'), safety):
            try: stale.unlink()
            except OSError: pass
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
        return self._result(True, 'Restored the state before the last edit', data={
            **self._public_shape_native(restored_record['native']), 'status': 'NATIVE_GEOMETRY_REVERTED',
            'committed_document': str(path), 'native_file_preserved': True, 'native_mutation_started': True,
            **readback,
            'preserved_components': list(restored_record['native'].get('components', {})),
            'rebuilt_components': [], 'added_components': [], 'removed_components': [],
            'edit_strategy': 'restore_saved_state', 'history_depth': len(history_entries(path)),
            'timings_ms': timer.result(), 'working_view': working_view, 'images': images, 'warnings': warnings,
            'acceptance': 'EXECUTED_NOT_DELIVERY_VALIDATED'})

    def _edit_shape_program(self,code,parameters,document_path,expected_revision,observe,execution=None,
                            patch=None,accept_warnings=None,validation='full'):
        if execution is None:
            execution = {'native_mutation_started':False, 'source_preserved':None, 'phase':'preflight'}
        path=Path(document_path or '')
        expect_progress(self._runtime, path, 'edit')
        timer=PhaseTimer(self._runtime.record_progress)
        timer.start('preflight')
        previous_ids=previous_warning_ids(path)
        restart_note=prepare_build_memory(self) if path.is_absolute() and path.is_file() else None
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
            code,program,changed_lines=edited_program(record,code,patch,parameters,lambda:global_values(doc,record))
            reconcile,_,_=prepare_reconcile(record,program)
            updated=changed_components(record['program'],program)
            focus_names=changed_body_names(record['program'],program,record['native'].get('components',{}))
            before_bodies=body_facts(self,doc,focus_names)
        blocked=self.ui_preflight('execute_model_code',{},mutating=True)
        if blocked: return blocked
        timer.start('checkpoint')
        checkpoint=Path(tempfile.gettempdir())/'SolidworksMCP'/('shape-edit-'+uuid.uuid4().hex+'.SLDPRT')
        checkpoint.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,checkpoint)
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
                if reconcile['remove'] or reconcile['build'] or reconcile['added_parameters']:
                    edits=reconcile_native(self,doc,working,program,timer=timer)
                else:
                    edits=update_native(self,doc,working,program,timer=timer,changed=set(updated))
                if Path(self._get_doc_path(self.app.ActiveDoc)).resolve()!=path.resolve():
                    raise ProgramError('DOCUMENT_CHANGED','Active document changed during edit')
                timer.start('record')
                working.update(program=program,source=code,revision=uuid.uuid4().hex)
                working['native']['program_hash']=program['program_hash']
                write_record(doc,working)
                if program.get('appearances'):
                    # Rebuilt faces come back uncoloured: every rule is applied again.
                    timer.start('appearance')
                    from .appearance import apply_program_appearance
                    execution['appearance']=apply_program_appearance(self,doc,working)
            timer.start('save')
            saved=self.save_document(str(path))
            if not saved.get('success'): raise ProgramError('SAVE_FAILED',saved.get('message','Cannot save edit'))
            committed=True
        except Exception as exc:
            restored=False
            try:
                self.app.CloseDoc(self._get_doc_title(doc))
                shutil.copyfile(checkpoint,path)
                opened=self.open_document(str(path))
                restored=bool(opened.get('success') and hashlib.sha256(path.read_bytes()).hexdigest()==checksum)
            except Exception:
                pass
            predicted,causes=failure_causes(exc,program)
            return self._error(getattr(exc,'code','NATIVE_EDIT_FAILED'),str(exc),
                stage=getattr(exc,'details',{}).get('stage','native_edit'),
                document_restored=restored,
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
        fast=validation=='fast'
        changed_names=set(changed_body_names(record['program'],program,working['native'].get('components',{})) or [])
        # fast: the kernel check and exact extents cover only the bodies this edit changed.
        warnings.extend(body_health_warnings(self,doc,working['native'],names=changed_names if fast else None))
        release_undo(doc)
        memory=memory_warning(warnings)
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
        return self._result(True,'Native shape definitions updated',data={
            **self._public_shape_native(working['native']),**edits,'status':'NATIVE_GEOMETRY_UPDATED',
            'updated_components':updated,'changed_bodies':changed_bodies,
            'committed_document':str(path),'native_file_preserved':True,'native_mutation_started':True,
            'revision':revision,'parameters':values,'body_state':body_state,
            'changed_source_lines':changed_lines,'patch_applied':patched,
            'source_sha256':source_sha256(code),
            **({'accepted_warnings':accepted} if accepted else {}),
            **({'memory':memory} if memory else {}),
            **({'appearance':execution['appearance']} if (execution or {}).get('appearance') else {}),
            'history_depth':len(history_entries(path)),
            'timings_ms':timings,
            'working_view':working_view,
            'images':images,'warnings':warnings,'acceptance':'EXECUTED_NOT_DELIVERY_VALIDATED'})
