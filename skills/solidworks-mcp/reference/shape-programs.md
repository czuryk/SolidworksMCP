# Native shape programs

The model is a short editable program plus native solids, equations and ownership
metadata stored in SLDPRT. A sidecar is convenient, not the source of truth.
`model_api_lookup(topic="index")` owns the current signatures; choose individual
constructors or topics for constraints. This guide covers modeling decisions.

## Program budget

The interpreter accepts **1024 components** (512 before 6.46.0rc68). A tube, a pattern of 100 instances
and a combine each add one node: those three calls consume three components,
even after combine consumes the first two. Parameters and expressions add none.
Pattern count includes the seed, and does not change the component budget.
Read runtime values with `model_api_lookup(topic="limits")`; analyze returns
`component_count`, `max_components` and `remaining_components` in compact answers,
and `record`: how much of the 1 MB record of a part the program and its map take
(`RECORD_NEARLY_FULL`, `RECORD_LIMIT` before the build).
The 6.30.0rc1 matrix passed all 12 native fixture lifecycles on SOLIDWORKS 2026 SP2.1:
128/256/512 nodes across straight, curved, loft and lattice families. Individual
models still require native acceptance; large builds may take over an hour and
accumulate memory across a session. Nested patterns create many bodies from few nodes; heed
EXPANDED_GEOMETRY_HIGH. DRAFT_COMPLEXITY_LIMIT is the separate 2,000,000-point
retained draft budget, not a different component limit. Shared point arrays are
counted once; pattern, mirror and placement copies consume additional points.

For a connected union of supports and a platform, put the connecting platform
first. On a native failure the compiler may compute a deterministic order on
temporary copies and retry once, only when features and bodies are unchanged.
Inspect `boolean_diagnostics` for both orders and actual connectivity evidence.
Difference inputs are never reordered: the first component is the target.

## Choose the geometry before the operation

| Shape or relationship | Preferred construction | Lookup topic |
|---|---|---|
| Tapered round/elliptical body | `sectioned_solid` with a few stations | `model.sectioned_solid` |
| Round member following a curved path | `tube`; changing radius: `variable_tube` | `tube_path` |
| Hose, bent wire, handrail: straight runs with round corners | `pipe(name, points, radius, bend_radius)`: cylinders and tori, a light file | `model.pipe` |
| Any other section along a path (bead, rail, seal, frame) | `sweep(name, path, outline)` with the outline on `plane(name, curve=path)`; a ring: `torus` | `model.sweep` |
| A duct between two outlines (round to square) | `loft(name, [outline_a, outline_b])`, segment k joined to segment k | `model.loft` |
| Spherical cap / flattened round volume | `dome` / `ellipsoid` | `ellipsoid` |
| Axial profile made of straight spans | `revolve` | `model.revolve` |
| Axial profile with arcs, holes, a part turn, or about any axis | `revolve(name, outline, axis=, origin=, angle=)` | `model.revolve` |
| Stepped shaft or boss (flat shoulder) | `revolve` with two stations at one height: `[(0, 5), (10, 5), (10, 8), (20, 8)]` | `model.revolve` |
| Straight pin, socket, cuff | `tube` through two points: an analytic cylinder | `model.tube` |
| Tapered elliptical body with straight sides | `sectioned_solid(..., spans="linear")` | `pitfalls` |
| Rounded planar panel, solid mask | `rounded_prism` (radius 0: plain box) | `model.rounded_prism` |
| Plate, bracket or fin with a polygon outline | `prism` | `model.prism` |
| Ring, bushing, band | `revolve(..., closed=True)` | `model.revolve` |
| Slot, pill, capsule section | `rounded_prism` with `corner_radius = min(width, height)/2` | `model.rounded_prism` |
| Rounded or bevelled edges | `fillet` / `chamfer` with an edge selector; two sizes `(a, b)`, `full_round=True` for the end of a plate | `edges` |
| A primitive pointing along X or Z | `axis=` on `rounded_prism`, `revolve`, `dome`, `sectioned_solid` | `pitfalls` |
| A local group moved/rotated together | `frame` + `place` | `placement` |
| A polygon of more than about 12 sides that a parameter only shifts | `prism` at a fixed place, then `place(name, [prisms], frame=model.frame(origin=(0, 0, shift)))`: its sides stay plain lines | `pitfalls` |
| Detail following an analytic family/path | `surface_point`, `path_point`, `path_tangent` | `dependencies` |
| Attachment to an actual host face | `face_anchor` + `anchored_extrude` | `face_anchors` |
| Curved panel, skin, recess or normal gap | `surface_patch`, then a Boolean if needed | `surface` |
| Union, cut or common volume | `combine` with explicit inputs | `dependencies` |
| Exact symmetry | Build one side, then native `mirror` (a default plane or a `plane`) | `model.mirror` |
| Repeated element in a row or around an axis | `pattern(count=, step=)` / `pattern(count=, axis=, center=)`: one native feature; about a free axis or by an angle `axis=((point), (direction)), angle=`, along a curve `along=, follow=` | `model.pattern` |
| Peg and socket, flush insert, hinge, collar, jointed limb, hollow cup | Start from a template | `templates` |
| Inlay that wraps round a cylinder (mouth, label) | Ring intersected with a sector: template `curved_inlay`, not a wide `surface_patch` mask | `pitfalls` |
| Panel, recess or panel outline (groove frame) on a cylinder or sphere | `surface_panel(name, radius=, angles=(a0, a1), heights=(h0, h1), depth=, outline='rect'/'frame', line_width=, mode='cut'/'raise')`, then a difference (cut) or union (raise) | `model.surface_panel` |
| Profile with arcs or splines on any plane (lamp housing, vent, window) | `plane` + `outline` + `extrude` (new, cut or join) | `freeform` |
| Drafted pocket, boss up to a body, recess under a curved face | `extrude(..., draft=, until=('up_to_body', c) / ('offset_from_face', model.face(...), -depth), scope=[body])` | `freeform` |
| Groove or parting line on the real surface | `surface_curve(name, host, points, direction=)` (a helper curve, also an input of surfaces) | `model.surface_curve` |
| Freeform skin through curves (car body panel, pod, hull) | `curve` + `boundary_surface` / `loft_surface`, caps with `planar_surface(sheet, at=)`, `knit` into a solid (6.39) | `surfaces` |
| Thin shell of a curved skin, a body cut by a curved sheet | `thicken(sheet, t, toward=)`, `cut_with_surface(target, sheet, keep=)` | `surfaces` |
| A coloured zone on a face (lamp, lens, label, lip) | `outline` + `split_region(name, host, outline)` + `appearance(region, rgb)` (6.40) | `regions` |
| A window cut out of a sheet, or a patch kept from it | `trim_sheet(name, sheet, outline, keep=)` | `regions` |
| Lamp niche with drafted walls, a recess under a curved face | `recess(name, host, outline, depth=, draft=, floor='plane'/'offset')` (6.41) | `recipes` |
| Glass, lens or emblem plate set into a pocket | `pocketed, piece = inlay(name, host, outline, inset=, thickness=)` | `recipes` |
| Trim strip or window frame standing on a curved face | `raised_strip(name, host, outline, height)` | `recipes` |
| A flat face cut into a curved body (a wedge, a bevel) | `facet(name, host, outline)` on a plane | `recipes` |
| Panel gap, door or bonnet line along the real surface | `groove(name, host, points, width=)`; `profile='v'` or `'rect'`; a groove that runs out to a point: `groove_run` | `recipes` |
| Channel for a wire, a cord or a seal strip in a flat face | `channel(name, host, points, width, depth)` | `model.channel` |
| Holes or a boss square to a curved wall | `surface_holes(name, host, points, diameter, depth)`; `on_surface(host, near)` gives point, normal and x direction for a `plane` | `model.surface_holes` |
| Geometry two parts share, the other side of a joint | `include(file, only=[...])`; `grow(name, component, by)`; the piece a cutter takes out: `piece(name, cutter, clearance=)` | `model.include` |

Use rounded sections for rounded members. A flat polygon extruded in depth will
keep its slab-like character even if its Front outline matches. Choose the
construction that explains both Front and Right views; use the perspective
reference to resolve depth and overlap. Rounded dimensions are appropriate for
an illustrative reference. Only a fit-critical detail justifies tighter checks.

## Small complete program

Send as `execute_model_code(mode="create", output_path=<new absolute path>, code=...)`:

```python
H = model.parameter("H", 100)
body = model.sectioned_solid("Housing", [
    (0, .18*H, .14*H), (.50*H, .24*H, .17*H)])
cap = model.dome("Cap", radius=.24*H, height=.12*H,
                 center=(0, .49*H, 0))
model.combine("HousingWithCap", [body, cap])
arm = model.tube("Arm", [(.26*H, .44*H, 0),
                         (.34*H, .28*H, 0), (.32*H, .10*H, 0)], .035*H)
model.mirror("OtherArm", [arm], plane="Right")
```

This demonstrates native parameters, rounded volumes and symmetry; it is not
a deliverable template. Review resulting solids before deciding which detail
needs correction. Reuse helpers/loops for repeated features instead of issuing
one MCP call per sketch entity.

## Parametric dependencies

Keep positions and dimensions as expressions in `model.parameter`. Do not call
`float` or `model.value` to freeze a dependent dimension. Declare fixed assembly
clearance independently of a global height parameter; scaling every coordinate
also scales gaps. Native parameter cycling must rebuild saved geometry without
regenerating the source.

Placement and Boolean inputs are consumed. Use their resulting component in
later operations; Mirror copies its seed. Stable component names allow the
compiler to preserve independent features through edits. Round edges with
`model.fillet` / `model.chamfer`: they belong to the program, rebuild with their
input and do not block later topology edits. Manual fillets added through
`expert_tools` are outside the program and can block topology reconciliation.
An inventory check diagnoses ownership conflicts; it cannot certify every
native definition.

## Details that avoid failed attempts

- Optional positional-looking arguments such as `center`, `plane`, `frame`,
  `origin`, `direction`, `offset` and `fraction` are keyword-only where lookup
  shows `*`. `face_anchor` requires named `origin` and `direction`.
- `dome.center` is its base center; `ellipsoid.center` is its volume center.
  A rounded prism lies in XY with depth along Z unless `axis` says otherwise.
- `sectioned_solid` with three or more sections is one smooth loft and bulges
  between sections. Use `spans="linear"` when the sides must be straight.
- A component consumed by `combine`, `place`, `fillet`, `chamfer` or as a patch
  mask has no body. Inspect and observe the resulting component.
- The standard Right view looks from +X; Front looks from +Z.
- A tube path must bend more gently than the tube is thick. The tangent at an
  interior point is half the chord between its neighbours, so a short segment
  next to a long one turns sharply. Space the points evenly; start a tube that
  seats on a flat face with two points in line with the face normal. analyze
  warns with `TUBE_BEND_TOO_TIGHT` and names the points. Such a sweep can build
  at one size and fail when a parameter scales the model.
- A mask almost as wide as its curved host makes a bad `surface_patch`
  (`SURFACE_PATCH_WIDE_MASK`): build a wrapped inlay as a ring intersected with
  a sector, template `curved_inlay`.
- `surface_panel` replaces hand-written ring/sector helpers: one line and one
  component (one of the 1024) per panel or outline. Natively it is one sweep of
  its section along the arc (a frame: two sweeps and a cut inside the component)
  with no equation-manager entry; an edit of its angles, heights or radius
  rewrites the curves in place. Against ring/sector intersections a part with
  three panels had 6 components instead of 16 and built in 4.0 s instead of 6.2 s;
  its curved faces are B-splines (`surface_types`), exact to 1e-6 mm in
  extents. Angles are degrees about the axis (Y: 0 = +Z
  toward +X), at most 180 per panel; on a sphere the heights run from the centre
  (`origin`) and stay inside the inner radius; a frame line is centred on the
  panel edge; `corner_radius` must be 0.
- `revolve` heights may repeat once for a step; they must not decrease. An outline
  that turns back (a ring, a collar) needs `closed=True`.
- A cutter that stops short of a parallel face leaves a skin: analyze warns with
  `NEAR_COINCIDENT_CUT` (cutter, body, gap, line). Let cutters pass through the
  surface they open (a window cutter reaching past a sloped side), never end
  0.05-0.3 mm inside it.
- A validation error names its place: `component`, `line`, `source_line`; for
  `SECTION_ORDER` the station and its height, for a crossed outline the two
  segments and the crossing point in model coordinates. Fix that line.
- Exact ellipsoid mode requires constant `rz/rx`. Independent radii need explicit
  `approximate=True`; declared extents do not certify the whole fitted surface.
- `surface_patch` needs a direct, unconsumed supported host with one body.
  Make the patch **before** placing or combining the host. A one-body result of
  `place` or `combine` is not itself a supported patch host. The mask is consumed;
  the host remains available. Offset/thickness follow the actual surface normal.
- A face anchor's sketch is perpendicular to its constant ray, not tangent to
  the face. Positive extrusion follows the ray; a negative depth reverses it.
  Use a surface patch for conformal contact, not a translated flat panel.
- Active placement axes must retain nonzero values and signs during direct
  parameter cycling. Consult `placement` before planning a range through zero.

## Planes, outlines, curves and extrudes (6.38)

```python
box = model.rounded_prism("Box", 60, 40, 20, 0, center=(0, 10, 0), axis="Y")
floor = model.plane("Floor", origin=(0, 12, 0), normal=(0, 1, 0))
lamp = model.outline("Lamp", floor, [("line", (-12, -6), (12, -6)), ("arc", (12, -6), (18, 0), (12, 6)),
                                     ("line", (12, 6), (-12, 6)), ("arc", (-12, 6), (-18, 0), (-12, -6))])
model.extrude("LampPocket", lamp, operation="cut", until="through_all", draft=(25, "outward"), scope=[box])
```

- `plane`, `outline`, `curve` and `surface_curve` are helpers: no body, not in
  `draft.bodies`, hidden in the part. A plane is never consumed; an outline is
  consumed by the one extrude that uses it. A solid where a plane or outline is
  expected (and the other way round) is `INVALID_COMPONENT_TYPE`.
- Plane coordinates `(u, v)`: Front X, Y; Top X, -Z; Right -Z, Y. A
  `model.plane` starts them at `origin` (`points=`: at p0, `fit=`: at the
  centroid) with u along model X projected, along `x_dir`, or with `points=`
  from p0 toward p1. `coords="model"` takes `(x, y, z)` on the plane instead. Errors name the segment (`OUTLINE_OPEN` with
  the gap, `OUTLINE_CROSSING` with the point).
- An extrude runs along the normal of its outline plane; `direction` only picks
  the side. `cut` and `join` act on `scope` alone: a touching neighbour stays a
  body of its own. The result body takes the extrude's name; the scope is
  consumed, an end body or face host is not.
- `("offset_from_face", model.face(host, origin=, direction=), d)` stops d mm
  before the face; a negative d runs past it: `-1.1` is a recess 1.1 mm deep
  that follows a curved face (`translate=True`, the default).
- Ends SolidWorks refuses (measured; analyze warns `EXTRUDE_END_UNCOVERED`):
  a boss `until="up_to_next"` ends at the first body ahead that covers the
  whole outline (a stepped body is followed step by step) and is refused when
  no single body does; a cut `up_to_next` goes through the first body ahead
  that covers the whole outline, cutting the scope bodies on the way, and is
  refused when that body is out of scope; `("up_to_body", c)` is refused when
  `c` covers only part of the outline, while `up_to_face` extends its face past
  the edges. Every body before an `up_to_next` extrude is one of its inputs:
  rebuilding one rebuilds the extrude and everything after it.
- Every extrude is checked after the build (side of the change, end along a ray
  inside the profile, 0.02 mm) and one other variant is tried:
  `components[name].extrude.attempts`. `EXTRUDE_DIRECTION_UNRESOLVED` lists both.
- The draft is exact for blind, mid_plane and through_all; ends at a body or face
  are estimated (listed in `estimated`).
- Built from the resolved numbers without equations: a program edit that changes
  them rebuilds the component; a native global-variable change alone does not
  move it. A surface curve and an extrude ending at a body or face are rebuilt
  when their host changes, even in place.

## Surfaces (6.39)

```python
c1 = model.curve("C1", [(0, 6, 0), (0, 0, 4), (0, -6, 0), (0, 0, -4)], closed=True)
c2 = model.curve("C2", [(15, 8, 0), (15, 0, 5), (15, -8, 0), (15, 0, -5)], closed=True)
c3 = model.curve("C3", [(30, 6, 0), (30, 0, 4), (30, -6, 0), (30, 0, -4)], closed=True)
skin = model.boundary_surface("Skin", [c1, c2, c3])
cap_a = model.planar_surface("CapA", skin, at=(0, 0, 0))
cap_b = model.planar_surface("CapB", skin, at=(30, 0, 0))
pod = model.knit("Pod", [skin, cap_a, cap_b])          # a closed solid
```

- A sheet is a surface body, not a solid: `draft.sheets` lists it, never
  `draft.bodies`; inspection and export take solids. combine, pattern and place
  take solids only; `mirror` takes solids or sheets (not both in one call).
- Curves (`curve`, `surface_curve`, one-loop outlines) are not consumed:
  neighbouring patches share the curve between them and `knit` joins them there.
  `knit` consumes its sheets, `thicken` its sheet, `cut_with_surface` its target
  (one sheet may cut several bodies; the last cut takes it out of the part unless
  `keep_sheet=True`); `planar_surface` consumes an outline.
- Closed sections with corners are joined corner k with corner k (`match='corners'`):
  start every section at the same corner (`SECTION_STARTS_APART`). When SolidWorks
  joins them a corner off, the build refuses the skin (`SECTION_MATCH_SHIFTED`).
- Neighbouring curves run the same way (`SURFACE_CURVE_REVERSED`). Between the
  curves the skin follows a natural cubic through matching points (measured to
  0.002 mm); boundary and loft surfaces through the same curves are the same
  surface. dir1 alone gives the cleanest skin: dir2 curves across more than two
  dir1 curves ripple (`BOUNDARY_DIR2_RIPPLE_RISK`); outer dir2 curves must run
  through the ends of the dir1 curves (`BOUNDARY_ENDS_OFF_CURVE` names the gap).
  There is no tangency argument: SolidWorks ignored it in four variants.
- Car body flow: half skin through open curves whose ends lie on the symmetry plane,
  `mirror` it, `knit(..., solid=False)` both halves, cap the open loops with
  `planar_surface(shell, at=...)` and `knit` into a solid. `KNIT_T_JUNCTION`
  warns where a corner of one sheet lies inside an edge of another (the knit
  tears there); `KNIT_NOT_CLOSED` after the build names the open edges.
- One-sided operations take a point, not a side: `thicken(sheet, t, toward=p)`
  (or `both=True`), `offset_surface(sheet, d, toward=p)`,
  `cut_with_surface(target, sheet, keep=p)`. The side is checked with a ray
  after the build and the other one tried once (`components[name].thicken`,
  `.offset`, `.cut` list the attempts).
- Sheets left at the end of a create or edit are hidden once the part has a
  solid (a visible surface body turns every body of a STEP into one surface
  model, measured): `get_model_context` lists them in `surface_bodies`
  (name, visible); a later build shows the sheets it uses;
  `export_model` refuses a visible one (`VISIBLE_SURFACE_BODIES`: `hide_body`,
  then `save_document`). A boss `up_to_next` passes through sheets.
- The draft of a knit that closes is an exact solid, and so is what
  cut_with_surface leaves when the sheet parts the body (measured within 0.07 % of
  the native volume); thicken, and a cut whose sheet ends inside the body, are
  estimates (`estimated`).

## Zones and trimmed sheets (6.40)

```python
box = model.rounded_prism("Box", 40, 30, 20, 0, center=(0, 10, 0), axis="Y")
above = model.plane("Above", origin=(0, 40, 0), normal=(0, 1, 0))
lens = model.split_region("Lens", box, model.outline("LensOutline", above, [("circle", (0, 0), 6)]))
model.appearance(box, (60, 64, 70))
model.appearance(lens, (230, 200, 120))
```

- `split_region` is a helper (no body): the outline (consumed) is projected along
  `direction` (from the outline to the faces; default the side of the plane where
  the host lies) onto a one-body solid and splits the faces it meets. The host keeps
  its body, name and colour rules and stays usable for Booleans; the zone colour
  follows onto the result and survives edits (the zone is found again from the
  geometry: faces inside the outline that the outline sees first).
- SolidWorks splits a closed face on its far side too (a label in front of a
  cylinder splits its back): that piece keeps the body colour. On such a split
  face `GetExtremePoint` may miss an extreme by a few hundredths of a millimetre:
  `NATIVE_EXTENT_DISAGREES` reports it and every answer uses the corrected value.
- An outline with holes gives a zone with holes (a ring); `get_model_context`
  lists a region with `zone_faces`, `zone_area_mm2` and `outline_loops`.
- Put zones after the fillets and chamfers of the host: `edges='all'` would take the
  split edges as well.
- `trim_sheet(name, sheet, outline, keep=)`: keep outside the outline cuts a window,
  keep inside keeps the patch; the sheet and the outline are consumed.
- analyze warns `SPLIT_OUTSIDE_FACES` (the outline meets no face) and
  `SPLIT_DIRECTION_AMBIGUOUS` (the body on both sides of the outline plane: give
  `direction`); a native build refuses them, and `REGION_EMPTY`,
  `TRIM_REMOVES_ALL`, `TRIM_REMOVES_NOTHING`.

## Recipes (6.41)

```python
body = model.revolve("Body", [(0, 20), (80, 20)], axis="Z")
top = model.plane("Top20", origin=(0, 20, 0), normal=(0, 1, 0))
lamp = model.outline("LampOutline", top, [("line", (-6, -14), (6, -14)), ("line", (6, -14), (6, -6)),
                                          ("line", (6, -6), (-6, -6)), ("line", (-6, -6), (-6, -14))])
niche = model.recess("Lamp", body, lamp, depth=3, draft=20)
side = model.plane("Side", origin=(21, 0, 0), normal=(1, 0, 0))
rest, glass = model.inlay("Glass", niche, model.outline("GlassOutline", side, [("circle", (-40, 0), 5)]))
seam = model.groove("Seam", rest, [(20 * sin(radians(a)), 20 * cos(radians(a)), 24) for a in range(-80, 81, 20)])
```

- `direction` runs from the outline into the host; without it, against the
  normal of the outline plane: let the plane face out of the host, as a face
  normal does. `recess(floor='plane')` measures `depth` from the plane (put it on
  the surface) and opens the walls toward the surface at `draft` degrees;
  `floor='offset'` follows the face `depth` under it, straight walls.
- `inlay` returns `(host with the pocket, inlay)`: the inlay is a body of its own,
  `thickness` thick, its top `inset` under the face (or `proud=` above it, then
  the plane must lie farther out); both come from one outline and touch at the
  walls. `raised_strip` stands `height` proud with its underside on the face and
  does not consume the host (put its plane farther out than `height`). `facet`
  cuts away what lies of the host on the outer side of the outline plane inside
  the outline.
- recess, inlay, raised_strip and facet expand into planes, outlines and extrudes
  named after the recipe (`<name>_Floor`, `<name>_FloorOutline`, `<name>_Pocket`,
  `<name>_Blank`, `<name>_TopOutline`, ...): listed with the components, counted
  in the 1024, and an edit rebuilds only what changed (a deeper recess: its floor
  plane, floor outline and cut, then what is built on that body).
- `groove` projects the spline onto the live host at every build, splits it at
  turns over 30 degrees and into pieces of at most `max_piece_mm`, and cuts a
  circle `width` across along each piece, its centre on the surface (depth
  `width/2`; another `depth` needs `direction`). Measured: 0.149-0.150 mm deep
  along a 0.3 mm groove in 3 pieces, joints included. The host must be one body
  (`GROOVE_BODY_SCOPE`); the draft keeps the host (`estimated`).
- `model.face(host, direction=)` without `origin` starts the ray inside the
  profile of the extrude, so the face follows the outline.
- analyze warns `RECIPE_FLOOR_OUTSIDE` (the flat floor of a recess outside the
  host: the plane normal points into it), `RECIPE_NO_EFFECT` (nothing removed)
  and `RECIPE_REMOVES_MOST` (a facet taking more than half of the host): give
  `direction`.

## A whole body as one program (car-body-lite, 6.43)

The car-body-lite acceptance built a pebble 120 x 40 x 50 with a chin, a
front niche, a glass pane in a raised frame, a door gap and a dark lower band
from one program of 33 components, without `execute_python`: create 19 s, the
feature tree clean, draft boxes within 0.013 mm of the native bodies; one point
of one base curve moved rebuilt the base and everything on the body (16 of 33)
in 18 s with the colours. A wagon of 52 components (two windows, a proud badge,
a roof rail, a kinked groove) took 29 s. What made it work:

- Base: the car body flow above (half skin through open C curves ending on the
  symmetry plane, `mirror`, `knit(..., solid=False)`, two `planar_surface` caps,
  `knit`). Caps on the half skin would not close it: its one open loop is not
  planar.
- A recipe that consumes the host renames it (`recess`, `facet`, `groove`:
  `<name>`; `inlay`: `<name>_Pocket`); give the last one the name of the body
  (`model.groove("Body", ...)`). `raised_strip` and `split_region` keep the host
  and its name.
- A window plane `points=` through three points just outside the side: they are
  the corners of the pane, `(0, 0)` and `(|p1 - p0|, 0)` in plane coordinates.
  Keep the plane 0.8 mm or more off the surface over the pane and its frame: the
  pocket of `inlay` is cut from the plane, and `raised_strip` needs it farther out
  than its height. Planes are never consumed: one carries the pane and the frame.
- Rounded outlines and their offsets come from a helper in the program (`def`,
  loops, `sin`, `cos`, `hypot`, `atan2`, `** 0.5`): of numbers the math functions
  give numbers the helper can compare (since 6.44 `sin`, `cos` and `sqrt` too),
  with a parameter they stay expressions. A frame is the pane grown by 2.2 mm
  with a hole of the pane grown by 0.5 mm: two loops in one outline.
- A cut through the whole width (chin, diffuser) is an outline on a plane beside
  the body and `extrude(..., operation="cut", until="through_all")` toward it.
- `groove(..., direction=d)` takes the first hit of a ray from each point along
  `d`: put the points outside the surface. Without `direction` they may lie on it.
- Every detail sits on the body, so an edit of a base curve rebuilds all of them;
  a parameter of a detail rebuilds that detail and what follows it on the body,
  never the base. `analyze` with `document_path` and the patch names the same
  components (`plan.would_rebuild`) as the edit.

## Edit, view, finish

For a parameter change, obtain current context and call edit with
`parameters={"H": 120}` and no code. Pass `observe=false` unless the views are
needed: on a 300-component part they and the camera framing cost 30-60 s. For a shape change, send
`patch=[{"old": "17.8*u, 12.0*u", "new": "17.8*u, 11.0*u"}]`: every `old` must
match the embedded program exactly once, and the answer shows what was rebuilt.
A complete revised program in `code` remains available for large rewrites. Do
not create a new part for every refinement. `mode="revert"` undoes the last edit
without a rebuild. Every edit costs a full native
rebuild, so put related changes into one patch. Read `edit` if
topology/ownership changes fail.

The answer names `updated_components` (the changed components and everything
built from them) and `changed_bodies` (face count, volume and extent deltas):
check them against the intent of the patch.

A failed edit restores the saved part; `NATIVE_REBUILD_FAILED` lists the failing
native features in tree order with their component, and `likely_causes` holds
only the warnings about that component. The same edit can be sent again after a
`revert`. An identical edit that failed in SolidWorks is answered from its receipt
("Not executed again"): change the program or pass a new `idempotency_key`. One refused
before anything changed runs again as it is.

Working view follows useful completed components automatically, and create ends
with the whole model framed. A camera warning leaves successful geometry intact;
do not repeat the mutation to repair framing. For another angle or a local
review use `observe_model`; for a dimension or gap use `inspect_model`.

Saved older recipe versions are retained during edits. Do not rebuild an accepted
part merely to adopt new seam/equation formatting. Once actual task requirements
are met, use [model-delivery.md](model-delivery.md).
