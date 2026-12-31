---
name: solidworks-mcp
description: >-
  Build, edit, inspect and export native SolidWorks models through solidworks-mcp.
  Use for CAD modeling, reverse engineering from reference images or STL meshes,
  raster-to-sketch work and SolidWorks COM/MCP diagnostics.
  Read before calling a SolidWorks MCP tool.
---

# SolidWorks MCP

A model is a short Python shape program plus the native solids it compiles to.
Coordinates are mm: Y up, X width, Z depth. The compiler owns sketches,
selections, native equations, checkpoints and saving.

Lines with never, always, must or required guard the session, the part, the
user's files or a decision that is the user's; the rest is advice. When a case
calls for another way, take it and say why in one line.

## Tools

| Tool | Use |
|---|---|
| `get_model_context` | Start here: active document, revision, parameters, bodies with exact extents. `document_path` describes that part instead and leaves the active one active. `components=[names]` or `detail="full"` adds component records, `include_source=true` the embedded program. While another CAD operation runs it answers from its last live answer (`data.cache`) |
| `model_api_lookup` | Constructors, topics, examples: `"cheatsheet"` (3 KB) and `"pitfalls"` first, then single topics; `"templates"` and `"template:<name>"` for vetted joints |
| `execute_model_code` | `mode`: `analyze` (draft, no SolidWorks), `create`, `edit`, `revert`, `preview` |
| `compare_reference` | Model silhouette against a reference image or mesh, per orthographic view: draft before the build, `source="native"` before delivery |
| `probe_reference` | The reference mesh itself, COM-free, one numeric answer per call: `render` (shaded views, custom cameras, zone close-ups, the model beside it), `sections` (creases, slopes, crossings per station), `height_map` (relief, recesses and bumps with size and depth; in a `frame` of your own with `box`, as `probe_model`), `feature_lines`, `fit` (plane, sphere, cylinder, cone, torus), `components`, `symmetry`. `meshes=[{path, label, transform}]` adds parts of the reference (one reference for every mode); `outermost_part_map` says which labelled part is outermost in every cell and gives the lines between parts on the surface (the colour boundaries) |
| `compare_mesh` | Built bodies against a reference 3D mesh (STL/OBJ/PLY) in 3D: distances both ways and clusters, plus what distances hide: turned faces (`ORIENTATION`), moved or missing edges (`CREASE_SHIFT`, `CREASE_MISSING`), faces uniformly off below the tolerance (`SUBTOL_SYSTEMATIC`), each with the program components there; `accept` for intended differences, `baseline="last"` for what changed; `reference_meshes=[{path, transform, component}]` for a reference in several files, `ignore_inside` for its inner faces |
| `section_reference` | One plane section of the built bodies and the reference mesh: distances and an overlay; `zone=[[min],[max]]` keeps both sections inside that box and frames the overlay on it |
| `measure_reference` | Extents of single elements in a reference image; `color=[r,g,b]` for an element inside the figure |
| `inspect_model` | Numbers from the built bodies: only the checks you ask for — fits (`body_pairs`, with `fit_check`, `zone`, `local_minima`), every pair at once (`interference`), a body sliding into its host (`insertion`), sections, `printability={}`, `precision="tessellation"` (STL defects before export); `bodies=[names]` adds body facts; on an assembly `checks="asm.check..."` (topic `mechanisms`) |
| `probe_model` | The built part (or `source="draft"`: its program, COM-free) in a frame of your own: `rays` (hits with the component that made the face), `height_map` (depths, RECESS/BUMP, npz), `sections` (polylines per body), `diff_reference` (height maps of the model and a reference mesh: difference regions) |
| `observe_model` | Native views, close-ups (`components`, or `bodies=[names]` on any part, also above 64 bodies), `cameras` for custom views (`box_mm` or `fit` frames a camera on its own region), `fit="content"`, `color_by="body"`, `highlight=[components]`; every frame has `mapping` from model mm to its pixels; `display` shaded or shaded_edges, a camera's own `width`; of an assembly `hide`, `opaque`, `explode`, `section`, `labels`, `pose` change the picture only; `compare_with=` another model, a program, `"previous"` or a label of `history` stands beside it |
| `export_model` | Checked SLDPRT, STEP, one STL per body, manifest; `appearance=true` adds colours (STEP AP214, 3MF with body names), `step=false` leaves the STEP out |
| `wait_operation` | Collect an operation that answered `RUNNING` or `QUEUED` |
| `get_executor_status` | COM-free: busy or quarantined, server version, SolidWorks memory, the MCP client and its wait limit |
| `reconcile_session` | Only for a quarantined session (unknown outcome) |
| `get_request_status` | Receipt of an earlier mutation by its key |
| `expert_tools` | Everything outside the constructors: `list`, `describe`, `call` |

Expert tools to know by name:

| Tool | Use |
|---|---|
| `history` | Kept states of a part or an assembly; `pin="before RC"` keeps one for good, `mode="revert"` with `to=<label or id>` restores it |
| `drive_mate` | Moves an assembly by one distance or angle mate, photographs the positions and puts it back |
| `print_check` | Thin walls, gaps a slicer closes, rows of slots, printability: of a part, a draft (`source="draft"`) or an STL |
| `mesh_geometry` | A triangle mesh as numbers for a program: outlines, holes, stations, the placement that mates two meshes |
| `solve_camera`, `overlay_model`, `photo_to_model`, `blueprint` | A photograph or a scanned drawing against the model, without SolidWorks |
| `route_hose` | The shape of a hose or cable between two ports, its tightest bend and the points for `model.tube` |
| `set_part_color`, `export_print_set`, `identify_print`, `pack_and_go` | One colour for whole parts; a print folder that follows the parts, and which versions a slicer project holds; a copy with everything it refers to |
| `rebuild_references`, `bind_mesh`, `cancel_operation`, `session_lease`, `server_memory` | Documents that use a changed part; the mesh of a graphics part; stop a long operation; SolidWorks for one session; memory of the server |

Tools that take `document_path` activate that part or open it when it is closed.
Read-only tools then make the document that was active before active again
(`active_restored`), and so do `execute_model_code` edit and revert;
create keeps its new part active.
The revision describes the content (program, parameters, features, solids), not the
spelling of the path, the view or the display.

Views travel as thumbnails of at most 256 px beside their files (`images[].path`):
`return_images="inline"` sends them full size, `"paths"` none
(`SOLIDWORKS_MCP_RETURN_IMAGES` sets the default). Look at a file when a detail matters;
`wait_operation` delivers views as the original call asked.

## Draft first, build once

A native build takes minutes, a draft about a second.

1. `get_model_context`, then `model_api_lookup("cheatsheet")` and `model_api_lookup("pitfalls")`;
   read one topic when the part needs it (`freeform`, `surfaces`, `recipes`, `regions`,
   `templates`; `python` for scripts, `assembly` and `mechanisms` for assemblies, `history`,
   `printing`, `pictures`, `mesh_numbers`). `topic="all"` is about 165 KB: avoid it. A constructor (`"model.sweep"`)
   answers its text with an example that builds. `pitfalls` lists behaviour that otherwise costs a probe part. `*`
   marks keyword-only arguments. Helpers and loops work with the injected `model`; no imports.
2. Read the references as volumes and write the whole program with a few named
   parameters; settle the main volumes in the draft before details, and details
   before rounds, zones and colours: a detail cut into a wrong base is built twice.
   For a typical joint start from a template: `model_api_lookup("templates")`
   lists them, `"template:hinge"` returns code that builds as written. Repeat a
   body with `model.pattern`, not a loop. Panels, recesses and panel outlines on a
   cylinder or sphere are one line each with `model.surface_panel`. A profile with
   arcs or splines on any plane, a drafted pocket, a boss up to a body or a recess
   under a curved face is `model.plane` + `model.outline` + `model.extrude`
   (`cut`/`join` act on an explicit `scope`; also about four times quicker than `model.prism`
   for a polygon of more than about 12 sides when a side, the depth or the center follows a
   parameter; without one a prism is as quick; a polygon that a parameter only shifts is a prism
   at a fixed place moved by `model.place`, which saves SolidWorks gigabytes: `pitfalls` 21), a
   groove line on the real surface
   `model.surface_curve`: see [shape-programs.md](reference/shape-programs.md),
   topic `freeform`. A freeform skin through curves is `model.boundary_surface` or
   `model.loft_surface`, closed with `model.planar_surface` caps and `model.knit`
   into a solid; `model.thicken` and `model.cut_with_surface` make shells and
   curved cuts (topic `surfaces`). A convex shell (a hull, a car body) is one `model.loft` or
   `model.boundary_surface`, never a stack of layers: that leaves steps and hundreds of faces. A coloured zone on a face (lens, lamp,
   label) is `model.split_region` + `model.appearance(region, rgb)`, a window in a
   sheet `model.trim_sheet` (topic `regions`). A lamp niche with drafted
   walls, glass in a pocket, a trim strip, a flat facet and a panel gap are one
   line each: `model.recess`, `model.inlay`, `model.raised_strip`, `model.facet`,
   `model.groove` (topic `recipes`). A bead, rail or seal of any section is `model.sweep`, a
   hose or tube with bends `model.pipe`, a flat-floored channel for a wire `model.channel`, a
   duct between two outlines `model.loft`, holes square to a curved wall
   `model.surface_holes` (`model.on_surface(host, near)` gives the point, normal and x direction
   there for any other feature), a groove that runs out to a point `model.groove_run`. Geometry two parts share lives in one file, `model.include('common.py')`;
   the other side of a joint is `model.grow(name, component, 0.2)`, never a second drawing of it. A whole part of the car-body class (skin, chin,
   niche, glass in a frame, door gap, coloured band) is one program of about 90 lines
   that builds in 20-30 s ([shape-programs.md](reference/shape-programs.md), "A whole
   body as one program"), not `execute_python` work.
3. `execute_model_code(mode="analyze", code=..., draft_views=["front", "right"])`
   returns the predicted extents of every body, silhouette images and `warnings`.
   The draft evaluates every combine, mirror, pattern and placement on meshes: bodies
   with cuts have the extents of the built part (about 0.05 mm; a smooth
   `sectioned_solid` bulges between its sections as the native loft does); only bodies built on
   native faces (`surface_patch`, `anchored_extrude`, extrudes ending at a body or face,
   `thicken`, `groove`, a surface cut whose sheet ends inside the body) are listed in `estimated`.
   Fillets and chamfers are not drawn. Surfaces (sheets) are listed in `draft.sheets`, not
   `draft.bodies`. `draft.predicted_faces` and `record` say how heavy the part gets.
   The interpreter allows **1024 components**, including consumed nodes, patterns,
   placements and Booleans; a `surface_panel` is one of them, a frame outline too.
   Check `component_count`, `max_components` and
   `remaining_components`; `model_api_lookup(topic="limits")` gives active limits.
   Inspect each new native model and heed memory warnings. Nested patterns
   also have an expanded-complexity warning and a
   separate draft point budget; shared arrays count once, transformed copies separately.
4. With reference images call `compare_reference(image_path, view, code=...,
   height_mm=...)` per orthographic view: IoU, a table of left/right extents per
   height level with deviations in mm (worst first) and an overlay. With a reference
   mesh pass the mesh as `image_path` or `reference_mesh` (and `transform`): the server renders its
   silhouette in model coordinates. Correct the reliable proportion mismatches. Do not
   loosen tolerance to pass the draft; keep the agreed tolerance for the final check.
5. `mode="create"` with a **new absolute .SLDPRT path**. Read the returned
   Front/Right/Isometric views and the warnings. To build a part a shape program made again from scratch
   (an edit is blocked), `create` over its path with `replace=true`: the old part goes into its edit history
   (`mode="revert"` brings it back); open assemblies and drawings that hold it show the new part, and its mates are
   made again (`mates_with_errors` names those whose port is missing, `mates_lost` those that do not hold: edit the
   assembly). It works for assemblies too. A part with unsaved changes, or one that was not made by a program, is
   refused.
   A `create` that fails late keeps what it built as `<name>.failed.SLDPRT`: look at it, correct the program and
   call `create` with `resume=true`; equal components stay.

Do not build probe parts to learn extents or proportions. Tracing, measurements
and extra preflight calls are not a prerequisite to the first volume.

## Part without a shape program

`get_model_context` says `document_editable: false`: the part was built by hand or by
scripts. The tools that read still work on it (`observe_model`, `inspect_model` with
`bodies`, `body_pairs` and `printability`, `probe_model`); changes go through
`expert_tools` → `execute_python`. Per step:

1. One script file per operation, run with `script_path` and `args`; shared code through
   `register_helpers` (register again after an MCP server restart; the list belongs to the
   server process and every session of it runs the same helpers: `script.helpers` in the
   answer names the files that ran).
2. `checkpoint=true` on every script that adds, deletes or redefines features. Save first
   (`save_document`): a saved part is checkpointed in about a second, an unsaved one
   through a SaveAs copy (up to a minute and a half on a large part).
3. Use the helpers before raw COM: `model_api_lookup("python")` lists them with their
   failure answers and the raw calls that worked, `model_api_lookup("python_build")` the
   build layer: `feature`/`exists` (no tree walk), `bodies`, `volume`, `bbox`,
   `plane`, `curve`, `outline`, `skin`, `knit`, `thicken`, `cut_with_surface`,
   `delete_face`, `edges`, `fillet`, `chamfer`, `copy_body`, `move_body`, `suppress`,
   `hide`; sheets and faces edited: `trim_surface` (one piece per call, the
   piece by a point on it; a list of tools trims in turn; `trim_mutual` trims
   sheets with each other), `extend_surface`
   (`up_to`, `up_to_point`), `fill_surface` (`tangent_to`, `curvature_to` with the
   continuity measured, also merged; `merge`, `solid`), `replace_face`, `move_face` (`rotate={'about':
   edge or axis, 'angle'}`); a result that fails its check is
   deleted again (`deleted: true`). Print inserts: `insert_and_pocket(host,
   outline, plane, floor, clearance=0.10)` cuts an insert out of a copy of the host down
   to a floor (a depth under the plane, a sheet, a plane, or `{'offset': d}` under the host
   surface; the outline also as segments with arcs and splines) and its pocket with the
   clearance at the walls, checks the insertion path, gaps, thickness, overlap and faults,
   and rolls back a refused step or a failed check; `insert_fit` checks any pair. `host` may be
   a list of the bodies the pocket runs through (one insert joined from a piece
   of each, a pocket in each).
   `extrude_checked` for every cut and boss (it tries
   the variants, checks volume and rays, ends at a sheet with `{"type": "up_to_face",
   "sheet": name}` or a plane with `"plane": name`, and explains a variant that never
   builds: `diagnosis`; `merge=<body>` joins that body only, and its guard rejects a
   variant that changes another body or adds bodies), `sweep_checked(kind,
   path, diameter= | profile=)` for every sweep and sweep cut (the path sketch
   selected as a feature, the result checked against path length x profile area and by
   rays; `NO_FEATURE` names the tightest bend and the pieces that do not build),
   `revolve_checked(kind, sketch, axis=None, angle=360)` for every revolve and revolved cut
   (the result checked against area x centroid distance x angle; the command
   `revolve_boss` takes `cut=true`), `loft_checked(kind, profiles)` for every loft and loft
   cut (a new body checked against the frustum of the sections from below, a twisted
   loft named;
   `sweep_checked` also takes a helix or a curve through points as its path), `combine`,
   `rename_body`, `ray_cast`, `feature_index`, `insert_at`. Prefer new features at the
   end of the tree: a mid-tree change rebuilds everything after it. Never edit a sketch
   upstream of delete face, converted edges, split lines or up-to-face features: their
   face references broke whole chains. Elsewhere an upstream edit can be the cleaner fix:
   checkpoint first, then read `feature_health` and `changes.name_lost`. These helpers are
   young: report a refusal that looks wrong instead of working around it with raw COM.
4. Give every body you refer to a name of its own right after it is made. A Combine
   consumes the names of its inputs for good: the result is called after the Combine
   feature and the old names stay reserved; `combine(..., keep_name=True)` frees the name
   of the first body first so the result can take it (`name_reserved` when it cannot).
5. The answer of a script has `changes` (bodies added, removed, renamed and changed, sheets
   apart in `sheets_*`, a body that changed kind in `became_sheet` or `became_solid`; the
   features added and removed among the last 24 of the tree; `kernel_faults` of the solid
   bodies it changed) and `feature_health` when the feature count changed or the part rebuilt.
   A failed script carries them too while SolidWorks answers (`post_state: read`); after
   `post_state: unavailable` call `feature_health`. `healthy` is false while a warning is new
   to this server (`new_warnings`, the first report of a part counts all): read them by name.
6. Give every script its part: `execute_python(document_path=...)` activates it (opening it
   silently when closed) and refuses with `DOCUMENT_MISMATCH` before the script when another
   document stays active; without it the script runs on the ACTIVE document. Every
   answer names its document (`data.document`). A `namespace="session"` call on another
   active part without `document_path` is refused (`DOCUMENT_CHANGED`).
7. Kept colour rules (`set_face_colors(keep=true)`) are painted again after each tree change
   on the bodies the change touched (`colour_rules="changed"`, the default;
   `"all"` repaints every face, `"defer"` nothing until `save_document`); an `inside_outline`
   rule also decides again the bodies under its outline that a change uncovered.
   `set_face_colors` reads only the bodies its rules can colour (a `body`, `feature`, `bbox` or
   outline; a rule with none of them reads every face). A reading script
   takes `post=[]`: no tree check, no health, no colours; `timings_ms` in every answer says
   where the time went.
8. Numbers before pictures: `inspect_model(body_pairs=...)` for fits and overlaps,
   `inspect_model(interference={"min_clearance_mm": 0.1})` for every pair of bodies at once,
   `inspect_model(insertion={"body", "host", "direction"})` for an insert and its pocket,
   `probe_model` for heights and sections, `ray_cast`, `distance` and `angle` in scripts;
   `observe_model` with `return_images` left at its default.
9. For custom views pass `cameras` without `views` (or with `views: []`): the cameras
   alone. Read-only tools (`observe_model`, `inspect_model`, `probe_model`, `compare_mesh`,
   `section_reference`) take `expected_revision: "current"`; `get_model_context(detail=
   "revision")` gives the revision without the extents of every body; a `STALE_REVISION`
   carries `current_revision`. `export_model` still needs the exact revision.

## Keep the feature tree readable

A person opens the part after you and has to find each detail in its feature tree: folders by detail and names
that say what each feature is.

- Part without a shape program: name features and bodies area first, in plain words: `FogLampL_Niche`,
  `FogLampL_Lens`, not `Cut-Extrude41` or `BOSS_FOG_L`. A script that adds three or more features must end by
  putting all it made into the folder of its detail: `group_features(made, "Fog lamp L")` (`made`:
  reference/patterns.md, section 17). They follow one another at the end of the tree, so nothing moves and no body
  changes (about 6 s on a 1500-feature part, no rebuild); the next script of the same detail adds to that folder
  while it ends the tree. A later fix of a detail gets a folder of its own at the end (`Fog lamp L fix`): never
  move features up into an older folder.
- Part with a shape program: the program declares the folders, one per area, named for what the area is
  (`Body`, `Wheels`, `Chassis`; a subfolder `Wheels/Front`): `model.folder('Body')` before the nodes of the area,
  `model.folder(None)` before nodes that belong to no area (topic `folders`). The tree follows the program order:
  keep the nodes of one area together, combines and mirrors at the end of their area (joins of several areas at
  the end of the program), or the area becomes `Body`, `Body (2)` (`FOLDER_SPLIT`). Name nodes area first
  (`Head_Visor`, `ArmL_Upper`); a folder name is never a node name. Edits keep the tree as a fresh `create` makes
  it: a rebuilt or new node is built at its place inside its folder, a folder change rebuilds nothing. Never
  rename, move or fold its features by hand: change the program. A part an edit before 6.46.0rc66 changed may be
  out of program order (`placement: end_of_tree`, `FOLDER_NOT_CONTIGUOUS`): one `create` with `replace=true` over it
  restores the order and makes the folders.
- Assembly: name every mate (`name=`), declare the components of one unit together, and make a unit with parts
  of its own a subassembly.
- A part of under about 20 features needs no folders. When `group_features` refuses (`NO_FOLDER`,
  `NOT_ALL_GROUPED`), go on and say so in the report: geometry checks come first.
- A tree you did not build: do not regroup, rename or reorder it unless the user asks; how to tidy it then:
  reference/patterns.md, section 17.

## Assemblies

Read `model_api_lookup("assembly")` before working on one, `"mechanisms"` when something moves or must be put in.

- Prefer an assembly program to raw scripts: `execute_model_code` with `asm = assembly(name)`,
  `asm.part(name, 'parts/x.SLDPRT', at=(x, y, z), rotate=('y', 90), fixed=True)`, `asm.define` + `asm.place` for
  more instances, `asm.check.no_interference()`, `asm.check.clearance(a, b, min=, max=)`, `asm.check.mass()`.
  `analyze` first (no SolidWorks: component boxes from the part programs, possible overlaps), then `create` with
  `output_path=<.SLDASM>` (one call, checks measured), `edit` with a `patch` (only what changed is touched;
  `analyze` with `document_path` and `patch` shows the plan), `revert`. Paths are relative to the assembly folder.

- Mates: place by matrix what does not move, mate what moves (a wheel on an axle) or what states the
  intent of a placement (a lid on its housing). Mate only named reference geometry: give parts ports in their shape
  program, `model.port(name, origin, axis, x_axis=None)` (the coordinate system `<name>`, its Z axis `<name>_Axis`
  and the plane `<name>_Plane`; `add_port` does the same in a script on a part without a program), name planes with
  `model.plane`; `'Front'`, `'Top'`, `'Right'` are the default planes (exact case). In the program:
  `asm.mate.coincident(lid.plane('Top'), block.plane('top'), align='aligned', name='lid_on_block')`,
  `concentric(wheel.port('bore'), axle.port('shaft'))` (turn and slide stay free), `distance(a, b, mm)` (signed with a
  plane: positive on the side the normal of `a` points to), `parallel`, `perpendicular`, `angle(a, b, degrees)`,
  `lock(c1, c2)`. Two ports coincident put only their origins together (every turn stays free). A mated component
  is free by default and its `at` is where the solver starts; the first declared of a mated group stays fixed.
  `analyze` measures every mate on the placements first (`MATE_DISAGREES_WITH_PLACEMENT` names the component the
  solver will move). Every mate is checked (error code, solve state, measured intent, the mates before it) and
  rolled back when it fails: `create` answers `MATE_FAILED` (`cause`, `error_code`) and leaves no file, so fix the
  program and create again; `edit` answers it with the history for `revert`. The answer lists `mates.items`
  (`holds`) and `free_components`. `c.point(name)` (a reference point the part gets from
  `add_point(name, at=[x, y, z])` in a script) is coincident with a plane, an axis or a point, or at a `distance` from
  a plane; `distance(a, b, mm, min=, max=)` and `angle(..., min=, max=)` are limit mates (solved at the value);
  `asm.mate.width((c.plane('l'), c.plane('r')), (d.plane('l'), d.plane('r')))` centres `d` between two planes of
  `c`; `asm.mate.gear(a, b, (teeth_a, teeth_b))` couples two turning components. Screw, cam and slot mates are not made.
- Try changed parts before you build them: `analyze` with `document_path=<.SLDASM>`, `part_programs={component: file}` and
  `poses=[{joint: value}]` answers the overlaps and clearances they would have in the assembly as it stands.
- Moving, putting in, reaching: `asm.check.path` (several joints, or a component along its poses), `insertion(part,
  direction, distance)`, `access(screw, diameter=, length=)` (does the screwdriver reach it, how deep bites the shank),
  `seating()` (what every component sits on), `passage(start, end, diameter)` (does a wire go through),
  `free_map({joint: (low, high)}, goal=)`. `asm.pose("open", {"lid": 95})` names a position of the joints once for the
  checks and for `observe_model(pose="open")`; `narrowest` in an answer names the tightest pairs. A closed chain no joint describes turns by one of its mates:
  `asm.check.motion(mate='swing', values=[0, 90])`; read `branch_jump` and `not_solved`. The model stays where it is. On an
  assembly without a program: `inspect_model(checks="asm.check.seating()")`. A wire or a seal that is no component takes
  no part in any check: make it a part.
- Meshes of bought parts: `expert_tools` → `import_file` takes STL, 3MF, OBJ and PLY, cleans the mesh (welds,
  degenerate and repeated facets, normals), imports it without dialogs as `body="graphics"` (default), `"surface"`
  or `"solid"` (up to 40 000 facets) and reports the repair; with `save_as` the part keeps `<part>.mesh.stl` beside
  it. A component imported as graphics is measured by that mesh in `clearance`, `no_interference` and `motion`
  (`method: mesh`; the distance is exact, a pair that crosses, touches or lies inside an open mesh is `UNKNOWN`: name one
  that rests there in `ignore`); `analyze` gives the same clearance before the build (`draft_clearance_mm`, `open_mesh`)
  and the pairs that cross an open mesh (`draft_unknown`); a part imported before gets its mesh with `bind_mesh`; answers list
  it in `mesh_components` (a check: `measured_by_mesh`), not as unmeasured. `asm.part(..., mesh='file.stl')` binds a
  mesh of your own. An edit (and `analyze` with `document_path`) that moves a mesh component no check measures (left out
  of `no_interference`, named by no `clearance`) answers `MESH_COMPONENT_UNCHECKED` with how far it moved.
- What a check cannot measure is not a pass. A component with no solid body and no mesh to measure (a graphics
  part without its mesh file: `graphics_only`; a part whose files did not load: `no_bodies`; a `lightweight` one)
  fails every check that needs it (`passed: false`, `reason: UNMEASURED`, `unmeasured` names it), and every create
  and edit answer lists `unmeasured_components` (a `suppressed` one is listed and fails nothing). Model the
  interfaces of such a bought part as solids (see Functional and printed parts), or leave the mesh out on purpose
  with `exclude=[component]` (`asm.check.no_interference(exclude=[mesh])`, `asm.check.motion(..., exclude=[...])`)
  and tell the user it is not checked.
- The mates are measured before the checks. A free component on a limit mate can come to rest elsewhere in its range
  after a rebuild: the server puts such a component back at its start pose once (`reset_to_start`); mates that still
  do not hold answer `MATE_NOT_HELD` with the history for `revert`, and the checks are skipped. `placement_drift`
  names free components that stand away from their start pose; read it and `mates.items[].holds` before trusting a
  check. A component an edit moves gets its mates made again (a `lock` keeps the new relative pose). Checks report
  progress (each position of a motion sweep) and stop at `checks_budget_sec` (default 180 s; `checks_partial`,
  `not_checked`), or when `cancel_operation` asks; results of pairs that have not changed since the last run are
  kept (`reused_pairs`; `changed_only=False` measures every pair before a delivery); a sweep from a pose that already overlaps answers at once (`aborted: start_in_contact`). A motion
  check turns from the pose the component is in when it runs, not from the angle zero of the program.
- An angle mate measures 0-180 degrees against a plane, so a range through 0 or 180 cannot be one limit mate: give
  the part a port whose axis is at 45 degrees and mate `45 + angle` within the range.
- An open assembly that SolidWorks marks changed only because a part it uses was rebuilt (an edit of that part's
  program) is saved by the next edit of its program (`auto_saved: referenced_parts_rebuilt`). Otherwise
  `DOCUMENT_DIRTY` says why (`dirty_reason`: `manual_changes` with the components, placements, mates or features that
  differ from the record, `unsaved_parts`); `recommended_actions` saves exactly that document
  (`save_document` with `document_path`).
- Files of one name: SolidWorks takes an open document by its file name alone. While a copy, an archive or a second version
  of the project is open, an assembly would silently get its parts from there, so `create`, `edit`, `revert` and opening
  answer `DOCUMENT_NAME_TAKEN` (`close` lists the documents to close; one with unsaved changes is the user's decision).
  `COMPONENT_OTHER_FILE` names an assembly that shows files of another folder already (opened by hand beside them): no edit
  and no export; close it without saving, close the others and open it again (`create` with `replace=true` when the wrong
  files were saved into it).
- Subassemblies, patterns and motion: an assembly made by a program can be a component of another
  (`asm.define('wheel', 'wheel/wheel.SLDASM')`); it moves as one rigid body, give it a port of its own with
  `asm.port(name, origin, axis)` in its program and mate or turn it by `sub.port(name)`. Its parts are named
  `sub-1/part-1`; checks and motion take their bodies. `asm.pattern(seeds, count, step=(x, y, z) | axis=((point),
  (direction)), angle=)` and `asm.mirror(seeds, plane='Right', part_plane='Right')` add independent instances
  placed by matrices (a mirror needs a part symmetric about `part_plane`). Check a moving part without moving the
  model: `j = asm.joint('spin', wheel, axis=wheel.port('hub'))`, `asm.check.motion(j, angles=range(0, 360, 15))`
  (or `kind='slide'` with `travel=[mm]`): every position is measured on body copies, touching counts as contact.
  The check answers a summary: `margin_mm` and `closest` (position and pair), `first_contact` (the angle narrowed
  by bisection and the pair), `contacts` (runs of positions in contact and the worst of each pair); `analyze`
  predicts the same on the draft solids, so check the motion there before `create`. In a script:
  `motion(component, (component, 'hub'), angles=range(0, 360, 15))` answers every position too, and `children(c)`.
  On any open assembly without a program: `inspect_model(motion={"moving": ["wheel-1"], "axis":
  {"component": "wheel-1", "feature": "hub"}, "angles": [0, 15, ..., 345]})` (or `travel` in mm, `{point,
  direction}` for the axis) answers the same summary; `verbose=true` every position.
- Top down: let the assembly program drive its parts. `d = asm.parameter('axle_d', 4.0)` declares a
  parameter (a number), `asm.part_from_program('axle', 'axle.py', 'parts/axle.SLDPRT', parameters={'d': d})` places
  a part its shape program builds (`code=` for the program text); pass the assembly parameters into the
  `model.parameter` names of each part program, e.g. `parameters={'bore': d + fit}`. `analyze` drafts the parts
  from their programs; `create` builds them first (a file built by the same program and values is reused, another
  answers `PART_EXISTS`). Change the design with `edit` and `parameters={'axle_d': 5}` (or a patch): only the parts
  whose program or values changed are rebuilt (`plan.parts_rebuild`, `parts`), the checks are measured again and
  `baseline` names what changed since the last run (`clearance_mm` before and after, `new_overlaps`); `revert`
  puts back the assembly and the part files together. A part can be edited and reverted by its own program while its
  assembly is open; then an `edit` of the assembly with nothing changed measures again
  (`PART_CHANGED_OUTSIDE` for a part program). A pocket for one part in another, top down:
  `asm.pocket(host, tool, depth, clearance=0.25, up='Y')` with host a part of `asm.part_from_program` and tool placed
  where it sits, `depth` into host: the footprint of tool's draft seen along `up`, grown by `clearance`, is cut from
  the lowest point of tool up into the bodies of host it meets, written into host's program, so an edit that changes
  tool or its place cuts it again (`pockets` in the answer; the cut body takes the pocket's name;
  `POCKET_NO_EFFECT` when tool does not reach into host). In-context editing is
  a raw script path only: `with edit_component(c) as edit:` makes features through `edit.part` and always leaves
  the part again; `edit.result` names external references it made. Prefer part programs: they make none.
- A master part with the skeleton: keep the shared parameters, planes and ports in a shape program with
  no solid, `m = asm.master('skeleton', 'skeleton.py', 'parts/skeleton.SLDPRT')` (fixed at the origin); read values
  with `m.parameter('axle_d')`, place on its points with `at=m.point('hub')`, mate to it with `m.port('hub')`;
  `parameters={...}` of an edit sets its parameters. A change rebuilds the skeleton and the parts that follow and
  makes again the mates its rebuilt port broke.
- Mates in a script: `mate(kind, (component, feature), (component, feature), value=None, align=None, name=None)`
  makes one with the same check and roll back; `mates()` lists them (kind, alignment, components, entity points
  and directions, value, error); `free_motion(c)` tells which of `move_x/y/z` and `turn_x/y/z` the mates leave free
  (a wheel on its axle: `turn_z`); `ref(c, name)` is the feature for a raw `CreateMate`.

- A multibody part into printable parts: `expert_tools` → `split_part_to_assembly(document_path, groups={part:
  [bodies]}, directory, assembly_path)` writes a part file per group and an assembly of them in place; each file
  holds copies of its own bodies only, with no external reference (`link="derived"` inserts the whole source with a
  live link instead); body names, colours (face, feature, body, part) and the colour rules kept for those bodies
  stay; the answer compares volumes with the source and lists bodies in no group (`left_out`). Save the source
  first. Under a second and about 43 KB per part of 6 bodies of a 60-body source.

- Make one with `expert_tools` → `create_new_assembly`, then `save_document(filepath=...SLDASM)`;
  `open_document` opens one silently with every component fully resolved.
- Place parts by matrices in a script (`execute_python(document_path=<the .SLDASM>)`): `add_components([{path,
  at, rotate, fixed}, ...])` inserts many in one call, `add_component(path, at=[x, y, z], rotate=('y', 90))`
  one; components are fixed unless `fixed=False`; the answer reads the placement back (`placed`). `rotate` turns
  about the assembly axes through the component origin, in the order given. `set_transform(c, at=, rotate=)`
  moves one, `fix(c, state)`, `transform_of(c)`, `set_flexible(sub, flexible=True)` lets the parts of a
  subassembly move against each other in this assembly (the revision and `export_model` follow it).
  Turned rigid again, an instance that no mate ties and that is not fixed reads "no solution" in
  SolidWorks until it is solved again in place: `set_flexible` does that (`solved_again`) and names the state
  (`constrained`); `NO_SOLUTION` lists what stays unsolved and gives the call back, and `feature_health` names the
  mates with errors. SolidWorks names a component after its file (`block-1`,
  `block-2`): a name of your own does not survive reopening, so keep your own map.
- Numbers before pictures: `inspect_model` of an assembly takes `interference` (every pair of components) and
  `body_pairs` with endpoints `{"component": name}` and `min_clearance_mm`/`max_clearance_mm` (fits of printed
  inserts); in scripts `interference()` (`manager=True` cross-checks with SolidWorks' interference manager,
  `agrees`), `clearance(a, b)` and `bodies_of(c)` (body copies in assembly coordinates). Touching faces count as
  clearance 0 (`contact`), also when the kernel returns a sliver of their contact patch (under 0.05 mm3 and 0.01 mm
  thick: `contact_sliver`). Every overlap of components names its pairs of bodies (`bodies: [{a_body, b_body,
  volume_mm3, box_mm}]`); `inspect_model(interference={"include_internal": true})` and
  `asm.check.no_interference(internal=True)` also check the pairs of bodies inside each multibody component
  (`internal_overlaps`, `internal_too_close`).
- `asm.mate.hinge_angle(a_plane, b_plane, value, min, max, about=c.port('Hinge'))`: a signed hinge range (it may
  pass 0 or 180, a stop at 95 degrees); the server picks a plane of b (its own, its other default planes, its port
  planes, mated as `<port>_Plane`) that keeps the range on one side and makes an angle limit mate (`HINGE_RANGE`
  names the planes it tried and `port_turn_deg`: give b a port whose plane is turned that far about the hinge axis,
  its axis square to it). Motion checks count from the start pose of the program (`start_angle_measured` when a component stands
  elsewhere). `body_pairs` of an assembly take `sub-1/part-1`, `zone` and `local_minima`.
- A part without a program is drafted in `analyze` by its mesh (`asm.part(mesh=)`, the `<part>.mesh.stl` of
  `import_file`; the component says `draft: mesh`) or by the tessellation the last create or edit kept.
- Joints inside one multibody part (a crane of one part): `inspect_model(motion={"joints": [{"name": "yaw",
  "bodies": ["Turret"], "axis": {"port": "Pin1"}, "angles": [0, 15, ...]}, {"name": "pitch", "parent": "yaw",
  "bodies": ["Boom"], "axis": {"port": "Pin2"}, "angles": [...]}], "ignore": [["Turret", "Base"]]})`. An axis is
  `{point, direction}` in part mm, a port of the program or `{feature}` (a reference axis); a child rides on its
  parent; each joint is swept on body copies with the others held at `pose` (default 0), against the other bodies
  and the bodies of `documents` (parts in the same coordinates): `first_contact`, `contacts`, `margin_mm` per joint.
  List resting contacts (a turret on its base, a pin in its boss) in `ignore`.
- `compare_mesh` and `compare_reference(source="native")` take an assembly (the visible bodies of its components in
  its coordinates; graphics components by their meshes) or a part with `documents=[more parts]` in one coordinate
  system: bodies are labelled `<component>:<body>` (`<file>:<body>`), clusters name the `component`. Where bodies
  touch, `ignore_interfaces=true` keeps their contact faces out of the distances; creases are read on the outline of
  the touching bodies together (a turret on its base, an inlay flush in its pocket), as the reference shows it.
- `get_model_context` lists the components in tree order with `at`, `rotate` and `fixed`, the mates,
  `free_components` (neither fixed nor fully defined) and the revision; a script answer names `components_added`,
  `components_moved`, `components_fixed`, `mates_added`, `mates_failing`.
- `observe_model` shows an assembly (`components=[names]` for a close-up). For a picture for the user use its `hide`,
  `opaque`, `explode`, `section`, `labels`, `pose` and `color_by="body"`: never hide or move components in the document
  for a picture (topic `pictures`). `export_model` writes
  the STEP, one STL per part in the coordinates of that part (for printing), a 3MF with `appearance=true`, and a
  manifest with the parts and their instances; subassemblies too (every part once, the instances by
  their nested names). Save the assembly first.
- `feature_health` has an `assembly` section (missing files, over-defined components, mates with errors and the
  components they tie). A contradicting mate made by a raw `CreateMate` stays in the tree with error 47 and leaves
  its component over defined: delete it yourself (programs and `mate()` do it).
- The tools for the bodies, sketches and features of a part answer `ASSEMBLY_NOT_SUPPORTED` on an assembly (open
  the part); checkpoints, `delete_features` and `probe_model` still answer `PART_REQUIRED`, and
  `execute_python(checkpoint=true)` refuses to run on an assembly.
- Component files are loaded invisibly and count as open documents (memory warnings account for them).

## When the tools fall short: stop and propose

When the current work or project is too hard for the constructors and tools at hand,
above all when it keeps falling back to `execute_python`, **stop, tell the user and
propose targeted improvements to the server** that make such operations faster and
more reliable next time; do not work around the gap in silence. Check this when
planning too: a plan that needs scripts for most of the work is the same case. Signs:

- the same kind of operation (a cut, a face or edge pick, a measurement, a repair) goes
  to `execute_python` a second time, or most features of the part come from scripts;
- one step takes several attempts or flag variants because no tool says why it fails;
- a check is written by hand each time (rays, sections, volumes, colours) instead of
  read from a tool answer;
- an offline computation runs a second time: a script of your own with trimesh, shapely or
  manifold3d that measures, places, lays out or checks what a tool could. Say so in your
  next answer, not at the end of the project (two projects wrote about 20 such scripts
  before anyone asked).

First make sure the tool is really missing: `model_api_lookup` (topics, templates, the
helpers in `model_api_lookup("python")`) and `expert_tools` → `list` with a query. Then
report:

1. What is hard: the operation, how it is done now, what it costs (scripts, attempts,
   time) and what it risks (no draft, no parametric edit, fragile features, checks by eye).
2. Targeted improvements, one per operation, each small enough to build on its own: a
   shape-program constructor or recipe, an option of an existing tool, an `execute_python`
   helper, an `expert_tools` tool, a warning in analyze. For each: what it takes, what it
   answers and what it saves in time and quality.
3. The choice: implement the improvements first, or go on with the workaround.

Go on only after the user decides, and do not stop again for a gap they have already
decided on. In an unattended run do not stop: go on with the workaround and append the
gap, with its cost, to a `MCP_GAPS.md` next to the project notes. A part that already
exists without a shape program is not such a gap: follow "Part without a shape program"
above. A new part of the car-body class starts as one program (step 2 above); a car body
built by scripts took ~400 scripts and a week
([freeform-projects.md](reference/freeform-projects.md)).

## Warnings in analyze, create and edit answers

A warning you have judged harmless goes to `accepted_warnings` with `accept_warnings=[{"code", "component",
"min_gap_mm"}]` (or its `warning_id`) in the call, or for good with `model.accept_warning(code, component=...,
min_gap_mm=...)` in the program; `new: true` marks what the previous revision did not have.

| Warning | Meaning | Do |
|---|---|---|
| `NEAR_COINCIDENT_CUT` | A cutter face stops `gap_mm` (under 0.3 mm) short of a parallel face of its body: the native body keeps a skin that thin or fails to build. Names the cutter (`component`, `line`), `body`, `cut` and `target_component`; a corner a later fillet or chamfer takes away is no such skin and stays out | Move or extend the cutter past the face before building |
| `TUBE_BEND_TOO_TIGHT` | A tube path bends tighter than the tube is thick; the sweep may build and then fail when a parameter scales the model. Under half the tube radius create and edit refuse it | Spread the named path points or reduce the radius before building; for straight runs with corners use `model.pipe` |
| `NON_MANIFOLD_EDGE_PREDICTED` | Inputs of a union touch only along an edge or at a vertex: the body keeps a non-manifold edge and its STL fails the export check | Overlap them by 0.05 mm or move them apart; `export_model(mesh_cleanup="bounded")` splits such an edge |
| `EXTRUDE_END_CHECK_AMBIGUOUS` | The rays of the end check of a blind cut or join cross an opening or merged material even at their median | The build trusts the exact draft volume; a `'new'` body and `combine` removes the doubt |
| `RELIEF_SLIVER`, `PATTERN_ISLANDS`, `BRANCH_FIXED_AT_BUILD` | Pattern strips under 0.3 mm; stripe pieces under `min_width` joined the other colour; a branch decided at the parameter values | Widen the bricks or narrow the joints; accept or change the pattern; see the rule on branches |
| `SURFACE_PATCH_WIDE_MASK` | A mask almost as wide as its curved host: slivers, and pocket and insert end at the same plane | Narrow the mask or use template `curved_inlay` |
| `NATIVE_BODY_INVALID` | The kernel rejects a built body; `export_model` will refuse it | Change the named components or revert |
| `UNION_DISCONNECTED_PREDICTED` | The drafted inputs of a union make more bodies than expected (`pieces`, `gap_mm`, `certainty`): the native combine fails minutes later | Bring them into contact, add a bridge, or raise `expected_bodies` |
| `FILLET_EXCEEDS_GEOMETRY`, `CHAMFER_EDGE_TOO_FLAT` | A fillet or chamfer is more than half the thinnest extent of its body (every edge) or more than half the narrow side of the flat face it runs around (`planar_loop`; the thickness below does not matter): it cannot build. Exactly half is a full round and builds. A chamfer of one size fails as a whole when the faces at one of its edges turn by 45 degrees or less | Use `largest_suggested_mm`, round fewer edges, or give the chamfer two equal distances `(d, d)` |
| `FILLET_ROOM_TIGHT` | A face of the drafted body is narrower than twice the fillet; often still builds | `mode="preview"` with `components=[name]` decides in seconds |
| `EXTRUDE_END_UNCOVERED` | SolidWorks makes nothing of this extrude: a boss up to a body that covers only part of the outline, a boss up to next with no single body ahead covering it, a cut up to next whose first covering body is out of scope (`target_component`, `first_bodies`) | Move the outline, end it at a depth or with `up_to_face`, or add the body to scope |
| `BOUNDARY_DIR2_RIPPLE_RISK` | dir2 curves across more than two dir1 curves ripple the boundary surface between them (seen on a car body) | Use the dir1 curves alone, or patches of two dir1 curves |
| `KNIT_T_JUNCTION` | A corner of one sheet lies inside an open edge of another (`sheets`, `at`): the knit tears the edge there | Give each patch side its own curve, ending at the corner |
| `PLANAR_SURFACE_NOT_PLANAR` | The loop a cap closes is not planar (`deviation_mm`): SolidWorks makes no planar surface | Cap a planar loop or close it with a boundary surface |
| `SPLIT_OUTSIDE_FACES` | The outline of a split region or trim meets no face of its host or sheet: no split line | Move the outline over the faces or give `direction` |
| `SPLIT_DIRECTION_AMBIGUOUS` | The host lies on both sides of the outline plane | Give `direction`, the way from the outline to the faces |
| `RECIPE_FLOOR_OUTSIDE` | The flat floor of a `recess` lies outside its host: the outline plane normal points into the host, so the cut would run through it | Give `direction` from the outline into the host |
| `RECIPE_NO_EFFECT` | A recess, facet or inlay removes nothing of its host in the draft | Move the outline over the host or give `direction` |
| `RECIPE_REMOVES_MOST` | A `facet` takes more than half of its host: it cuts the side the plane normal points to | Give `direction` from the outline into the part to keep |
| `PLANE_CUT_PARTIAL` | A `plane_cut` or `half_space` with a `size` leaves material of the body on the cut side: its square around the point does not reach the whole body (`remaining_mm3`, `needed_size_mm`). Without `size` the cutter covers the body | Leave `size` out, or give at least `needed_size_mm` |
| `CUT_REMOVES_NOTHING`, `EDGES_NOT_FOUND`, `FACE_MISS` | A cutter that only touches its body, a fillet or chamfer that selects no edge, an extrude up to a face its profile does not meet | Fix the program: SolidWorks refuses it minutes later or builds nothing |
| `CUT_REMOVES_ALL`, `INTERSECTION_EMPTY` | A Boolean that leaves no body: the cutter covers its target, or the inputs share no volume | Check the order of the components (the first is cut by the others) and the side a plane keeps |
| `CUT_SPLITS_BODY`, `CUT_LEAVES_FEWER_BODIES` | Another number of bodies than `expected_bodies` | Say so in `expected_bodies` when it is meant |
| `CUTTERS_TOUCH_ALONG_EDGE`, `MESH_NOT_MANIFOLD` | Two cutters meet along an edge: the body holds together by a line, its STL is not closed (`mesh_check` in the answer looks at every changed body) | Let the cutters overlap or leave a wall between them |
| `SECTION_STARTS_APART`, `SECTION_SIDE_VANISHES` | Closed sections of a skin do not correspond corner for corner: it twists | Start every section at the same corner; `match='corners'` |
| `WALL_TOO_THIN` | Less than `min_wall_mm` of `model.print_settings`, or under a `model.channel` | Move the cut or thicken the wall |
| `FACE_COUNT_JUMP`, `FILE_SIZE_JUMP`, `MANY_STATIONS` | Twice the faces or MB after an edit, more than 24 sections: every later rebuild pays for it | Usually a detail swept along a spline: `model.pipe` and `model.channel` make planes and cylinders |
| `RECORD_NEARLY_FULL` | The program and its map nearly fill the 1 MB a part can carry | Patterns instead of loops, or two parts |
| `SYSTEM_MEMORY_LOW` | Windows runs out of memory and SolidWorks is not the reason: `held_by` names who is | The MCP server: `server_memory(clear_caches=true)` or a restart of the client; never a restart of SolidWorks for it |
| `SOLIDWORKS_MEMORY_HIGH` | SolidWorks keeps memory of every document it opens or builds (open documents, about 0.6 GB each, are not growth: `open_documents`); above `memory.auto_restart_above_gb` (half the RAM, 4-24 GB; the variable `SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB` overrides it, `auto_restart_source` says which) a create or edit restarts it first (`SOLIDWORKS_AUTO_RESTARTED`), not while several documents are open or when the build after the last restart already needed as much (`SOLIDWORKS_AUTO_RESTART_SKIPPED`) | Close the documents not needed; then save and `expert_tools` → `restart_solidworks` |
| `SOLIDWORKS_MEMORY_FORECAST` | The outlines that follow a parameter will take `memory_gb` of SolidWorks (over 4 GB), kept until it is restarted; `components` and `costliest` name them | Draw an outline a parameter only shifts at a fixed place and move the body (`model.place`), keep parameters out of polygons of many sides (`pitfalls` 21); restart SolidWorks after the build |

`preview_hint` in an analyze answer names the bodies the draft only bounds
(`estimated`): `mode="preview"` with those `components` builds them natively.

## Errors

The domain code is the error (`Error Code: SECTION_ORDER`, `error_name`). Errors of
the program carry `fix: "code"` and name the place: `component`, `line` (and
`call_line` inside a helper the program defines), `source_line`, and what is wrong
(station and values for `SECTION_ORDER`, crossing segments and point for a crossed
outline). Python errors in the program answer `PROGRAM_EXCEPTION`/`PROGRAM_SYNTAX`
with the line; a misspelt constructor, argument or name comes with the right one
(`did_you_mean`) or the constructor's `signature`. Errors of the document state carry
`fix: "state"`. Follow `recommended_actions`.

Every tool, nested `expert_tools` arguments included, refuses an argument it does
not declare: `INVALID_ARGUMENT` with `unknown`, `allowed` and `did_you_mean`.
A few aliases are renamed when the declared name is free (`path`,
`file_path` → `filepath` or `document_path`, `revision` → `expected_revision`; `tool`,
`args` → `name`, `arguments` of `expert_tools`); the answer lists them in `normalized`.
The MCP bridge of the Claude desktop app drops undeclared top-level arguments before they
reach the server (no `INVALID_ARGUMENT`: check the names against the schema) and fills in
every declared default, nested ones too; the server treats a filled-in default as not given
(`get_executor_status`: `client.transport.arguments`). So there a misspelt argument of a
main tool (`zone` for `box`, `view` for `views`) is ignored and the call runs without it —
measured with `probe_model(zone=...)`. Nested objects (`plane`, `cameras`, the `arguments` of
`expert_tools`) do reach the server and are refused with the allowed names.

## Edit

Use a fresh `document_path`/`expected_revision` and one of: a **patch**
(`patch=[{"old": ..., "new": ...}]`, exact replacements in the embedded program,
each `old` exactly once; preferred, because nothing else can change), a complete
revised program in `code`, or only `parameters`. Every edit costs a full native
rebuild: put related changes into one patch. Pass `observe=false` unless you need
the views: they and the camera framing cost 30-60 s on a large part; call
`observe_model` when you want to look.

- The answer lists `rebuilt_components`, `added_components`, `removed_components`,
  `updated_components` (every component whose definition changed, dependents
  included), `changed_bodies` (face count, volume and extent deltas) and
  `timings_ms`: confirm that only the intended parts changed. `mode="analyze"` with
  `document_path` previews that plan and the new draft without mutation.
- A failed edit restores the saved part. `NATIVE_REBUILD_FAILED` names the
  failing native feature, its component and the likely cause; follow
  `recommended_actions`.
- `mode="revert"` restores the state before the last edit in seconds, up to
  three edits back; `to=<label or id>` a state of `expert_tools` → `history`. Pin the
  state you may want back before a series of edits: the fourth one drops the oldest.
- `faces` and `file_mb` stand before and after in the answer, `mesh_check` says whether
  the mesh of every changed body is closed, `affected_assemblies` which open assemblies
  show the change; closed documents follow with `rebuild_references`.
- A parameter the program no longer declares is removed (`removed_parameters`;
  `PARAMETER_IN_USE` when an equation made by hand still names it).
- `rebuild_mode: forced_twice` is a good result: SolidWorks left curves stale
  after the first rebuild and a second one fixed it. `NATIVE_REBUILD_STALE`
  means it did not; the part was restored, repeat the edit with a new
  `idempotency_key`.
- A part with only unsaved view/display changes is saved before the edit
  (`auto_saved` in the answer). `STALE_REVISION` with `document_dirty: true` means a
  feature or parameter was changed by hand and not saved: ask the user whether to
  keep it (`expert_tools` → `save_document`, then `get_model_context`) or drop it.
- After a restart `include_source=true` retrieves the embedded program.
  `check_edit_compatibility=true` is useful after manual feature additions.
- Keep dimensions symbolic so the saved model rebuilds without Python.
- `validation` is `auto` by default: an edit that changed fewer than half of the
  bodies checks the kernel health and extents of those bodies only (`validation:
  fast (auto)` in the answer), and repaints only their faces; `"full"` checks every
  body, `"fast"` always the changed ones. `export_model` checks every body before
  delivery. `overhead` in the answer names the costliest stage around the native
  change when those stages took most of the time (`advice`, e.g. `observe=false`).
- `analyze` with `patch` and `parameters` drafts the patched program at those
  values (`parameters_applied`), also when it is valid only at them.
- `model.copy(name, component)` is a second copy of a component (its recipe is
  built again under new names); `model.split(name_in, name_out, component, cutter,
  outer_cutter=...)` cuts a removable part out of a body, with a clearance when the
  outer cutter is one clearance larger. `combine` takes `union`, `difference` and
  `intersection`. Programs may use `while`, `sorted`, `any`, `all`, `set`,
  `isinstance`, `sin`, `cos`, `sqrt`, `tan`, `hypot`, `radians`, `degrees` (these
  follow parameters and give plain numbers for numbers, so a helper can compare
  them) and `atan2`, `asin`, `acos`, `floor`,
  `ceil` (numbers only).

## Check

`inspect_model` answers a concrete geometric question with exact extents and
returns only the checks asked for (`bodies=[names]` adds body facts);
`body_pairs` (up to 32 per call) checks a fit without helper sketches, e.g.
`{"id":"neck","a":{"body":"Torso"},"b":{"body":"Head"},"min_clearance_mm":0.2}`.
`interference` checks every pair of bodies at once: pairs whose boxes lie
farther apart than `min_clearance_mm` are skipped, the others answer `overlaps`,
`too_close`, `unknown` and `passed`; `insertion` casts rays from a body back along its
way into the host (`blocked_share`, `blocked_at`).
Read each `passed` value (true/false/null); a value within 0.001 mm of a limit
passes with `within_numeric_tolerance: true` and `raw_mm`. The global minimum hides
local gaps (a sole on a plate reads contact): `fit_check: true` measures every
coaxial pin and hole from the analytic cylinders (radial clearance, coaxiality,
axial overlap, end gaps), `zone` limits the pair to a box and `local_minima: true`
lists each near-contact place. Zone and local places are measured on the
tessellation: each carries `state` (`contact`, `gap`, `inside`) and `tolerance_mm`,
the chord error of the facets there; within it a distance is contact, and a zone
limit inside that band gives `passed: null` — decide such a fit with `fit_check`.
`precision="tessellation"` checks the STL of every body as the export writes it
and names the defect places.

`probe_model` answers "what is there" in a frame of your own, read-only (topic
`probe_model`): `frame={"origin": [0, 30, 0], "u": [1, 0, 0], "v": [0, 0, 1]}` (w = u × v =
-Y: looking down; keep the plane in front of the surfaces), `box=[a0, a1, b0, b1]`, `step_mm`.
`height_map` lists RECESS/BUMP regions with extent and depth from the base plane and writes an
npz (one native ray per node, about 2500 rays/s, at most 250,000). Over a face curved within the
box the plane's regions follow the curvature; `base="quadratic"` (also in
`probe_reference`) measures from a quadratic instead and gives its radii (`base_surface`): a 3 mm
niche in a cylinder r 20 under a 27 mm box reads 3.01 mm, not 0.6. A region with `at_box_edge`
reaches the box edge (a sliver there is where the face leaves the quadratic). `diff_reference`
with `reference_mesh` gives model height minus reference height along w (`difference_mm`) and
the distance along the surface normal (`normal_mm`): the tolerance (`tolerance_mm`,
default 0.1) and the MODEL_ABOVE / MODEL_BELOW regions use the normal distance, so walls and
silhouettes seen at a grazing angle do not flood the list; MODEL_ONLY / REFERENCE_ONLY show
outlines that differ — the niche or lip a mean distance hides. `source="draft"` gives the same
answer for the program in a fraction of a second; `rays` names the component of every hit,
`sections` the outer loops and holes of every body in a plane. For a printed part add `printability={}`: whether the
assembled model stands on its base (`support.stable`, `margin_mm`,
`tip_angle_deg`, `near_resting_bodies` with their gap) and the thinnest wall of
every body; `thin_spots` gives place, thickness and area, `sharp_edge_area_mm2`
the wedges at edges (never a failure). Options: `contact_tolerance_mm` counts
bodies within that gap of the plate (a print clearance, edge contact);
`accept: [{body | component | bbox, min_mm}]` moves intended thin relief at least
`min_mm` thick to `accepted_spots`. `overhangs` lists per body the
down-facing surface that needs support printed with `up` up (`overhang_deg`, 45 from the
vertical by default): spots with place, height and `support_on` (`plate`, or `part`: an
undercut whose support stands on the part, `undercut_area_mm2`). A body standing on another body
of the model (an insert on its pocket floor) rests on it (`resting_on_bodies_mm2`), a support
ray that meets another body names it (`support_body`), and `contact_tolerance_mm` counts for
the overhangs too. `smoothness={bodies, grid}`
gives per curved face its curvature range and ripples and per edge how its faces meet
(corner, kink, tangent, smooth); in a script `curvature(face, point)` reads the principal
curvatures at a point and `smoothness(body)` the same as the check. `precision="delivery"` adds kernel and feature
health; it is cached per revision and reused by `export_model`.

Any positive overlap fails a clearance criterion, even when its numeric bounds
include zero. For intentional overlaps, omit clearance bounds and inspect
`relation` and `intersection_volume_mm3`.

**Before delivery a numeric check is required.** Run
`compare_reference(image_path, view, document_path=..., source="native")` for
every approved view (the silhouette of the bodies as built) and report its table.
With a reference **mesh** also run `compare_mesh`: a silhouette misses recessed
panels, buried or missing details and stray plates (IoU 0.98 with every panel
missing). For single elements (eyes, mouth) add one `measure_reference` batch with
`expected_mm` and `tolerance_mm`. Screenshots judged by eye do not replace this.

`observe_model(components=[...])` gives a close-up and restores the working
camera; `cameras=[{"name", "direction", "up"}]` adds custom views (without `views`, or
with `views: []`, the cameras alone) — `direction`
looks from the eye into the model: front `[0,0,-1]`, front-left (eye at -X)
`[0.55,-0.22,-1]`; a positive Z looks from the back. `fit="content"` crops empty
margins, `color_by="body"` and `highlight=[components]` add images coloured from
the tessellation (the part is not changed), `flat=true` gives predictable file
paths. The compiler frames completed components by itself. Frames show the view
as the user left it unless `display="shaded"` (colour checks: no edge lines) or
`"shaded_edges"` (the user's mode comes back, the answer names the
mode in `display`); a camera's own `width` makes a close-up larger than the
overview.

## Functional and printed parts

- A part from a description (a mount, a case, a toy) is judged by its fits and its printing. List the fixed inputs
  (bought parts, connectors, free space), the sizes you had to assume and what must come apart; when the concept
  leaves real choices, propose it in a few lines before the native build unless the user said to go ahead.
- Unless told otherwise assume FDM with a 0.4 mm nozzle. Design every piece in its print orientation and within
  the printer bed: faces looking down more than 45° from vertical and long bridges need support, so chamfer them,
  bring them into one plane, split the piece or move the feature. `inspect_model(printability={"up": "Y"})` lists
  the overhangs of every body: run it before showing a design. `up` is X, Y, Z, -X, -Y or -Z, `up_direction` any
  other direction `[x, y, z]`, `up_by_body` `{body: axis or [x, y, z]}` prints those bodies their own way
  (`support_by_body`; the others with `up`); a flat ceiling held on both sides of a span up to `bridge_max_mm` (10)
  is listed in `bridges`, not as needing support.
- Constructors for printed details (each a few native features, drafted exactly): `model.pipe(name, points,
  radius, bend_radius)` (straight runs with tangent bends: no capsules at the corners), `model.helix(name, radius,
  pitch, turns, wire_radius, axis=)` (a coil) and `model.thread(name, host, radius=, pitch=, length=, depth=,
  internal=, profile=)` (on a rod or in a hole: `'round'` a knuckle profile, `'v60'` the 60-degree flanks of a metric
  thread with a pitch/8 crest, `THREAD_FLANKS_TOUCH` when too deep for the pitch; `starts=` for a quick thread, `play=` in
  the nut (0.25), `lead_in=` so that it catches; `'cosmetic'` a SolidWorks
  cosmetic thread on the round edge of host at `center`, no geometry, for drawings), `model.relief(name, host, plane, pattern={'kind':
  'brick' | 'grid' | 'lines', ...}, region=(u0, v0, u1, v1), depth=, exclude=[polygons])` (joints over a flat face),
  `model.pattern_inlay(name, host, plane, region, depth, pattern={'kind': 'stripes', ...}, colors=[a, b])` (region a
  box `(u0, v0, u1, v1)` or a polygon `[(u, v), ...]`; a pocket and the coloured stripe bodies that fill it), `model.footprint(name, part, plane, offset=0.25)` (the outline of the
  bodies of another part by its program, for a pocket; FOOTPRINT_SOURCE_CHANGED in `get_model_context` warnings
  when that part changed: edit the pocket part to follow it).
- `if L >= 60:` and `float(L)` on parameters are decided when the program runs (BRANCH_FIXED_AT_BUILD): an edit with
  other parameters runs it again; a native parameter changed in SolidWorks does not switch the branch.
- A hose, cable or bent tube is `model.pipe` (up to 64 points, cylinders and tori, a light file); `model.tube` is a
  smooth curve. Where a hose hangs free between two ports take its shape from `route_hose` and read
  `min_bend_radius_mm`.
- A removable piece and its opening: `asm.part_from_program(name, from_part=body, keep='Cutter', clearance=0.2,
  output_path=...)` is what the cutter takes out, smaller by the clearance; an edit of the body rebuilds both.
- Split what cannot print flat or in one colour into pieces: pins of one size printed apart, inlays in pockets
  (`model.inlay`, template `inlay`; `insert_and_pocket` in scripts), glued pieces with a locating pin.
- List the interfaces of every bought part before designing around it: connectors (a plug with its body, its tail
  and the bend of its cable), tube fittings, buttons, cable exits. Find them on the mesh
  (`probe_reference(mode='height_map')` over the face that carries them) and model them as solids in the assembly
  (a part of their own, such as a routing part), with a clearance check to every printed part. The mesh of the bought
  part is measured too, but only as far as the mesh goes: a plug modelled nowhere hits the printed part only on the
  printer.
- Keep clearances as absolute parameters (templates: 0.25-0.3 mm a side). A hold that must survive ±0.1-0.2 mm of
  print error needs a flexing tab or a split pin, not a tighter gap; print snap arms and pins lying along their
  length. Offer a test print of a snap or a fit before the big pieces.

## Reference mesh (reverse engineering from STL)

- `transform` places the mesh in model coordinates: `{translate, rotate_deg,
  scale}` or `{matrix}`. A Z-up mesh with its front toward -Y needs
  `rotate_deg: [-90, 0, 0]`; `align="translation"` fits the remaining shift and
  reports it in `fitted_alignment` (add it to `translate` for later calls).
- A game scene (GLB/glTF): `probe_reference(mode="nodes")` lists its meshes; `meshes=[{path, node, label}]` takes
  one; `fit_size_mm` scales an unscaled reference (the answer gives the scale for `transform`). `mode="planes"`
  finds the flat regions of a low-poly model, `mode="centerline"` the axis and radius of a pipe in a `zone`,
  `mode="outline"` with `frame={"plane": "Front"}` the polygons of a projection (`section=true`: a cut) ready for
  `model.outline(..., coords='plane')`.
- A CAD part that came as triangles gives exact numbers: `expert_tools` → `mesh_geometry` (`mode="cad_faces"`: planes
  with outlines of lines and arcs, cylinders, cones, spheres, tori; `"features"`: holes, pins, pockets; `"stations"` for
  `model.loft_surface`; `"mate_search"`: `at` and `rotate` for the assembly). Its segments go into `model.outline` as they
  are; do not write a fitting script (topic `mesh_numbers`).
- From a photograph: name six or more points you know on the model, spread over its depth, in `solve_camera`; then
  `overlay_model` shows what does not fit and `photo_to_model` turns pixels into coordinates. A scanned drawing:
  `blueprint`, `documents=[...]` lists the lines the model has no edge for.
- Study the reference before writing the program and when a remark comes in:
  `probe_reference(mode="sections", sections={"axis":"Y","from":180,"to":206,"step":2}, zone=...)`
  gives per height the creases (`at`, turn) and the straight runs with their slope
  (a bevel, a taper); `mode="height_map"` with a `zone` and `direction="+Z"` finds
  recesses and bumps with their extents and depth (a camera window, a panel; on a
  curved panel `base="quadratic"`);
  `mode="fit"` the radius or plane of a region; `mode="render"` shows the
  reference (and with `document_path` the model) from any camera.
- `compare_mesh(document_path, reference_mesh, tolerance_mm=0.3)` answers
  `model_to_reference`/`reference_to_model` (mean, p95, max), clusters ranked by
  depth (`MODEL_OUTSIDE_REFERENCE` extra material, `REFERENCE_NOT_COVERED` a missing
  detail) and **findings** a distance metric cannot show: `ORIENTATION` (a face
  turned against the reference: angle, turn axis, share within tolerance),
  `DETAIL_MISMATCH` (steps, ribs, grooves the model does not follow),
  `SUBTOL_SYSTEMATIC` (a face uniformly 0.3-1 tolerance off), `CREASE_SHIFT` /
  `CREASE_MISSING` / `CREASE_EXTRA` (edge lines; `profile` rows give station,
  reference and model position). A shift of an edge by 1 mm or a face turned by
  10° reads "82 % within 1 mm" in distances and is exactly what the eye sees: read
  the findings, not only the mean. Each cluster and finding gives centre, box,
  `body`, `surface_components` and `nearby_components`.
- `accept=[{"component":"WaistBore","max_mm":12,"reason":"joint"}]` keeps intended
  differences out of the maximum, clusters and findings and checks them on their
  own; `baseline="last"` adds `delta_vs_baseline` (regions that improved and got
  worse since the previous comparable run); `sections` adds a station table;
  `feature_images=["normal","creases"]` writes angle and crease overlays.
  The answer is compact; `details_path` holds everything.
- For a detail, compare a zone with `include` and a tolerance below the detail's
  height; leave out what the model omits on purpose with `exclude`.
- Nothing is tuned to one size or mesh: lengths follow `detail_scale_mm` (1 mm for
  a 40-160 mm region, proportional outside it — `include` a zone to read finer
  detail), the sample spacing adapts to small parts, normals of a coarse low-poly
  reference are smoothed over its facets (creases over 15° stay sharp), and a long
  steady turn (an arc, a slot end) is a curve, not a crease. Leave
  `sample_spacing_mm`, `crease_step_mm` and the probe defaults unset unless a
  result asks for it.
- `section_reference(plane={axis, offset_mm})` checks one cross-section exactly.
- Hidden bodies: `compare_mesh`, `section_reference`, `probe_model`,
  `probe_reference(document_path=...)` and `compare_reference(source="native")`
  measure the visible bodies, like the native views; a hidden body named in
  `bodies` (all but the last have it) is measured. `hidden_bodies_left_out`
  lists what was left out.
- About 20-40 s for a 300-component part against a 500k-triangle mesh.
- Build skins from a few clean curves (4-8 points per spline, lines and arcs for outlines) and let the surface
  interpolate; fitting dense sections of a scan gave wavy, inflated bodies that were rejected three times.
- A large freeform rebuild (a car body: hundreds of features, mostly `execute_python`)
  has its own guidelines and a case review: read
  [freeform-projects.md](reference/freeform-projects.md) before planning it.

## Deliver

`export_model` to a **new directory**, or with `replace=true` over its own
earlier delivery. Bodies are written as `stl/<BodyName>.stl`. It checks
native/STEP/STL structure and preserves the source. Likeness, parameter cycling,
clearances and print readiness need the checks above. SolidWorks
writes the meshes itself: one silent SaveAs of the whole part to 3MF gives every
body (matched by exact extents and volume), the STL of all faces of a body is the
fallback. Strict STL validation is the default; a body that fails is written again
from its faces, then with finer chords, wider angles and coarser chords, before the export refuses it.
The STL/3MF system options are journaled and restored and the user's selection is
selected again; the answer has `stl_batch` and per file `stl_sec`. Read the
delivery reference before opting into mesh cleanup. `PART_CHANGED_BY_HAND` (of `export_print_set`
too) names what somebody changed in SolidWorks besides the program: the files are right, but tell
the user and ask whether the change goes into the program, because the next edit stops at it or takes
it back. `appearance=true` writes a
coloured STEP (AP214) and `model.3mf` whose objects carry the body names.
A visible surface body (sheet) is refused with `VISIBLE_SURFACE_BODIES`: while one is
shown SolidWorks writes every body of a STEP as one surface model. Shape programs hide
their leftover sheets themselves; on a hand-made part use `expert_tools` → `hide_body`
and `save_document`.

A folder that goes to the printer again and again is `expert_tools` → `export_print_set(directory, assembly= | items=)`:
an STL per object on its print face and `print_set.json` (`PART_REBUILT`: a mirrored part whose source changed, save
it); a repeated call writes only what changed and moves the old
versions to `Obsolete` (`dry_run=true` lists them). Before the user prints an old project ask `identify_print(file)` which
versions lie in it. `pack_and_go` makes a copy for somebody else that its programs can still edit.

Print files come with every `export_model` (`print=false` turns them off):
`print/stl/<body>.stl` in print orientation (bottom on z = 0, centred, long side along X) and,
when Bambu Studio is installed, `print/<name>.3mf` for the printer chosen in it (another nozzle of a bundled
printer gets a template derived from that printer's; `print.project.skipped` and `code` say why there is none):
one filament per colour (`model.appearance`; shades closer than `colour_tolerance`, RGB distance 12, share one:
`colours_merged`), plates by colour, multi-colour objects on AMS plates with the prime tower corner kept free,
options on plates of their own, the assembled position for the Assembly view, read back and
checked before the delivery is published; `print/plates.png` shows the plates. In the program:
`model.print_settings(component, down=(0, -1, 0), supports='tree', brim_mm=4)` (without `down`
the flat face with the least overhang is chosen), `model.print_group('Hazard insert', [yellow,
black])` (one multi-colour object), `model.print_option('Door_AMS', [door, emblem],
replaces=['Door'], plate='AMS', down=(1, 0, 0))` (one object, `down` as in `print_group`; options with one `plate`
share an OPTION plate, `replaces` may name bodies of other parts of an assembly). `print_settings={printer, process, filament, gap_mm, template_3mf,
bambu_check, title, colour_tolerance}`; the answer's `print.project.skipped` says why there is no project. `print.open_meshes` names bodies
whose mesh stays open. An
assembly gives an object per body of every component (`<component>:<body>`, a `print_group` of a part one object
per instance), coloured and ruled by the program of its part and placed as its instance for the Assembly view; the STL
of a part whose bodies touch (inlays) is checked body by body. Never run
the console Bambu Studio with `--load-settings` or `--load-filaments` (it took 64 GB and hung
the computer); `bambu_check=true` opens and saves the project in it under a 4 GB / 180 s job.

## Colours

- In the program: `model.appearance(component, (r, g, b) or "#rrggbb",
  surface_kind=None, bbox=None)` colours the faces that component made (and what it
  consumed) after every create and edit; later calls win; mirrored bodies copy the
  colour of the mirror-image face. Colours rebuild nothing. A zone inside an outline
  on a face (a lens, a lamp, a label) is `model.split_region`, coloured with
  `model.appearance(region, rgb)`: it keeps its colour through edits.
- The colour of the whole part is `model.part_color(rgb, look='matte')` in its program, or `expert_tools` →
  `set_part_color(rgb, parts=[...] | assembly=<.SLDASM>)` for parts already built: one value, no face touched; faces and
  bodies with a colour of their own keep it.
- On any open part: `expert_tools` → `set_face_colors(rules=[{rgb, component |
  body | feature, surface_kind, bbox}])` in one call, or `set_body_color` with
  `colors={"Torso": [46,48,52], ...}` for whole bodies (their faces too: a face
  colour wins over a body colour in SolidWorks). Then `save_document`.
- A mirror or pattern instance takes the colours of its seed faces again at every rebuild
  (`PropagateVisualProperty`, on by default: a mirrored headlight lost its colour that way).
  `set_face_colors` names such instances (`instance_colours`); colour the seed, or pass
  `keep_instance_colours=true` to switch the propagation off so the instance keeps its own
  colour.
- Rules that hold on a part without a program: `set_face_colors(rules, keep=true)` keeps
  them in the part (custom properties, saved with it; a `label` replaces its earlier rule), and
  `execute_python` that changes the tree, `delete_features`, shape edits and
  `apply_colour_rules` colour the faces a cut, split line or rebuild made new; the answers carry
  `colour_rules`. Beside component, body, feature, surface kind and box a rule picks
  `normal_dir=[x,y,z]` (outward normal within `normal_tolerance_deg`, 30, over at least
  `normal_min_share`, 0.5, of the face area; the answer counts `partly_facing` faces left
  out, such as the side of a knob) or
  `inside_outline={plane: {axis, offset_mm} | {origin, normal}, polygon: [[x,y,z], ...],
  direction}` (faces seen first through the outline, as `model.split_region` finds its zone).
  `list_colour_rules` and `clear_colour_rules(labels)` manage them.
- A component consumed by a Boolean (a cutter such as `Slot`) owns no face of the
  result; its rule takes the faces of the consuming body inside its drafted box
  (`matched_in_draft_box`). `rules_without_faces` names rules that coloured nothing
  (after an edit: on the bodies it changed).
- In `execute_python`, `face.MaterialPropertyValues = [...]` is written as a VT_R8
  array and read back (a plain list stores garbage on SW2026); `set_rgb(obj, rgb)`,
  `faces(body)`, `save_as_copy(path, prefs)` and `swconst.<name>` are available. Such a
  face colour reaches the screen with the next redraw: call `doc.GraphicsRedraw2()`.

## Long operations

How long one call may wait depends on the MCP client (`get_executor_status`:
`client`). Kiro (`kiro`, its requests time out after 24 h) and Claude Code
(`claude-code`) are long-wait clients: a call waits up to 600 s, and up to 1200 s
when asked (`client.long_waits: true`). In the Claude desktop app
(`local-agent-mode-*`) a call waits 115 s, up to 170 s when asked; versions of the app
before 19.39161 cut every call at 60 s and restarted the server, so there, and for any
client not listed in `SOLIDWORKS_MCP_LONG_WAIT_CLIENTS`, it is 45 s. A client that gives
up a call ("Request timed out") is remembered (`client.transport.gave_up`) and its calls
wait less. A longer operation answers a
short `status: RUNNING` with an `operation_id`: call `wait_operation(operation_id)`
until it returns the original result, then continue with its revision. This is not
an error; do not retry and do not reconcile. A longer `wait_sec` or
`execution_timeout_sec` is shortened to `client.max_wait_sec`.
A RUNNING answer of a script names its stage (`checkpoint`, `helpers`, `execute_python`,
`post:tree_state`, `post:health`, `post:colour_rules`); the server's own stages never show
`NO_PROGRESS_OBSERVED`, and the CPU time of SolidWorks is read for every RUNNING answer.
A RUNNING answer with an estimate says `suggested_wait_calls`; `get_executor_status`
between waits adds nothing.
A RUNNING answer also has `solidworks`: a dialog that holds the call (title and
buttons: a person answers it in SolidWorks) and whether the main window answers
(`responding`). With `stuck_suspected: true` (5 minutes without progress and without CPU
time or an answer of the window, or with a dialog nobody answered; an idle
SolidWorks and a dialog count) `expert_tools` → `restart_solidworks(force=true)` ends
SolidWorks by PID outside the queue, frees the queue and opens the documents that were open
again; it refuses with `NOT_STUCK` and the numbers while the call still works. Unsaved
changes are lost: never use it on a call that only takes long.
Another CAD call meanwhile keeps its place, also behind another server process: it answers
`QUEUED` with an `operation_id` of its own and runs by itself. Never repeat it: collect it
with `wait_operation` or withdraw it with `cancel_operation`, which also stops a check, an
export or a script that calls `progress()` at its next step. `get_model_context` answers
from its cache meanwhile. A call that needs the result of the one before goes after it. Send nothing else in the same message
as `wait_operation`: through the Claude desktop app bridge the other calls are answered
only after it returns. A script whose last printed line is already final can still run
for a minute or two: the server then reads the tree, its health and paints the kept
colour rules; wait for the result before the next CAD call.

Typical on a 300-component, four-body part: edit with
`observe=false` 26-36 s (rebuild 18 s), revert seconds, `inspect_model` with three
pairs and printability 28 s, delivery precision 7 s, native silhouette 1 s,
`compare_mesh` 20-30 s, analyze 2-6 s. Export, the part open and read before: 46-body figure 28 s, 29-body car 16.5 s,
a 185,000-facet tower 24 s. The first reading of a part in a new server process
(`get_model_context` or the export preflight) adds 10-14 s.

## Repeating a call

Mutations carry a receipt (`request_receipt`); the key is derived from document,
starting revision and payload unless `idempotency_key` is given.

| Situation | What the same call does |
|---|---|
| It succeeded and the document is still in that state | Answered from the receipt (`replayed: true`), nothing runs |
| A create failed and left no file, or the part was deleted | Runs again (`attempt: 2`) |
| The edit was undone with `mode="revert"` | Runs again |
| It was refused before anything changed (a document in the way, a part with unsaved changes, an error in the program) | Runs again: close or save what the refusal named and send the same call |
| The edit failed in SolidWorks | Not executed again; the message says so. Change the program or pass a new `idempotency_key` |
| The document changed to another state | `IDEMPOTENCY_STATE_CHANGED`: read the current revision and use a new key |
| `code_path` (or `script_path`) now holds another text | A new request: it runs (the derived key includes the text). With your own `idempotency_key` it answers `IDEMPOTENCY_CONFLICT` naming the file: pass a new key |

## Session care

- `expert_tools` document tools take `document_path` and work on that document whatever is active:
  `save_document` saves it in place, `export_file` exports it, `get_document_info` describes it (the server
  activates it and gives the active document back), `close_document` closes the document of that path (by path:
  two open documents may share a file name; one never saved gets a title of its own first) and keeps the active
  one active; a path that is not open answers
  `DOCUMENT_NOT_OPEN`. Every answer names the document it worked on (`close_document`: `was_dirty`,
  `discarded_unsaved_changes`). `save_document(filepath=...)` is a Save As of the active document: a native
  extension of another document type (a part as `.SLDASM`) or the file of another open document is refused
  (`INVALID_TARGET`, nothing saved).

- Other models and MCP clients use the same server without this skill:
  `model_api_lookup` topics `workflow`, `mesh_reference` and `appearance` carry this
  guidance. `SOLIDWORKS_MCP_SCHEMA_PROFILE=portable` serves schemas in a strict
  subset (automatic for Gemini clients), `SOLIDWORKS_MCP_INLINE_IMAGES=0` sends view
  files instead of images; `get_executor_status.client` shows both.
- Only a quarantined session (`get_executor_status`: `quarantined: true`) has an
  unknown outcome: resolve it with `reconcile_session(operation_id)` before
  another mutation; do not bypass it with a new request key. With
  `owner_alive: false` first run `expert_tools` → `restart_solidworks`.
- `restart_solidworks` refuses while unsaved documents are open; `save_unsaved=true`
  saves those that have a file first (`saved_before_restart`; a failed save stops it, a
  document never saved still needs `discard_unsaved`). Afterwards it opens the documents
  that have a file again in the same order, silently, makes the active one active and lists
  them with their revisions (`reopen=false` leaves SolidWorks empty). For a call that
  hangs use `force=true` (see Long operations).
- `server.code_changed_since_start: true` means the MCP process is older than
  the code on disk: ask the user to reconnect the MCP server.
- Failed calls carry `recommended_actions` with the exact tool and arguments to
  run next. Unknown modal dialogs are not auto-confirmed. What's Wrong is the
  exception: the server keeps it from opening during its calls and closes
  one that is open anyway when it is the only window in the way (`closed_dialogs`
  in the answer, with the feature errors).
- Every opening is silent: `open_document`, `restore_checkpoint`, restarts and the
  tools that open a closed part for `document_path` do not wait for "Open External
  Referenced documents" or "Rebuild". `open_document(external_references=...)`: `skip`
  (the default: referenced documents stay closed), `load` (loaded in memory) or `ask`
  (SolidWorks shows its dialogs); `open_warnings` names what SolidWorks reported. A script opens a part
  silently with `typed(sw, "ISldWorks").OpenDoc6(path, 1, 1, "", 0, 0)`. `expert_tools` →
  `list_external_references` shows the links of a part and their status;
  `break_external_references` breaks them once (a checkpoint first, then proof that no body
  changed; save afterwards), and the part no longer follows its source. Never
  `insert_features=true`: it inserts the source's features and rebuilds the whole tree (it
  hung a 1260-feature part). A part goes into a part without a link through
  `IPartDoc.InsertPart3(path, 1 | 512 | 1048576, "")`: body names and face colours come
  along, but the file holds the whole source. A body alone, with no link at all:
  `CreateFeatureFromBody3(body.Copy2(True), False, 1)`; the copy has no colours, so copy
  them face by face, each channel as `round(v * 255) / 255` (a value read back and
  written again loses one step).
- Several sessions may use one SolidWorks: they share its queue, and in one MCP server also
  its registered helpers and the `namespace="session"` names. For work of more than a few
  calls take the lease in a message of its own and go on only after its answer:
  `expert_tools` → `session_lease(action="acquire", label=<up to 80 characters>, wait_sec=600)`
  waits for the lease of another session and gives a token. Pass it as `lease_token` of
  `execute_model_code` and beside `name` of `expert_tools`: every call that changes documents
  is refused without it (`SESSION_LEASED`), in this session too; reading needs none, and no
  restart happens meanwhile. Work in short steps, renew before `expires_in_sec` runs out,
  `release` with `close_opened=true` at the end: it closes what you opened and left
  unchanged. Never touch the documents of another session, and pass `document_path` to
  every script. An answer with `foreign_activity` (SolidWorks restarted, documents opened, closed or saved by
  someone else since the last call of this server) means: read `get_model_context` again before an edit, and take
  the lease for long work.
- An assembly SolidWorks opens without some part files opens with `load_errors` naming them
  (`missing_references`; their components hold no bodies); an open that fails names them too. `import_file` of a
  STEP that holds an assembly answers the assembly and its components; `save_as` (.SLDASM) saves every part beside
  it in a folder it makes. A save that fails answers `SAVE_FAILED` with the import still open and unsaved, its parts
  named in the last folder of SolidWorks: close it (`close_document` without `document_path`, save=false) rather
  than saving it elsewhere by hand.
- SolidWorks never gives back about 55 MB of every document it opened in a window and about 90 MB of every one it
  created; an edit of a part that stays open costs about 3 MB (measured on SW2026). Keep a part open between edits
  and checks instead of closing and opening it.
- Open documents hold SolidWorks memory too (about 0.6 GB each for small parts on
  SW2026). The memory state counts them (`open_documents`) and does not take
  them for growth; the warning names them: close the documents you do not need before
  restarting SolidWorks for memory. `expert_tools` → `server_memory` shows the memory of
  the MCP server process itself.
- System options the server changes for a while (STL and 3MF export, coloured STEP,
  "Show errors every rebuild") are journaled on disk first and restored; a journal
  left by a killed server is replayed on connect (`preference_recovery`).
- `expert_tools` → `get_session_report` summarises a run: calls, failures,
  answer sizes, slowest operations.

`wait_operation` and executor status expose numeric progress for the current
phase, including `seconds_without_progress`. A heartbeat is not proof of an
advance. In an idle status `reader.progress.finished: true` is the last finished
operation: its age is not a stall. `expert_tools` → `get_session_metrics` is
COM-free while CAD is busy; executor status includes the last/current
tessellation method and elapsed time.
Completed results survive MCP reconnect for a bounded retention period and carry
`result_history.from_journal`; historical success does not verify today's file
hashes. RPC loss keeps the original HRESULT and does not trigger an automatic retry.

For a union of separated supports connected by a platform, put the platform first.
The compiler can attempt one verified reorder after an unchanged native failure;
read its connectivity diagnostics on failure. Never reorder difference inputs or
treat overlapping bounding boxes/point contact as proof of one valid solid.

## Turntable for a video

`expert_tools` → `present_model` turns the open part or assembly in front of the
camera for a screen recording; only the view changes. `{"action":"prepare"}` frames
the whole turn (the model takes 90 % of the graphics area, camera 12° above,
SolidWorks perspective) and shows the first frame; `{"action":"start"}` holds 2 s,
turns 360° in 0.5° steps every 33 ms (about 24 s, 30 frames per second) and holds
2 s. Speed is `step_deg` per `delay_ms` (time per frame, drawing included); also
`degrees`, `direction`, `start_yaw_deg`, `elevation_deg`, `perspective`, `fill`.
The axis runs through the centre of the visible bodies; when parts stick out to one
side (legs, a handle), put it through the main body with `pivot_mm` (`[x, y, z]` mm,
height ignored; `extreme_point` of the body in ±X gives its axis).
After `prepare` the same `start` reuses the frame, so a running recording does not
jump. A turn longer than the call answers `RUNNING`: collect it with
`wait_operation`. `{"action":"stop"}` answers at once and ends the turn; so does Esc
pressed in SolidWorks by the user. `{"action":"restore"}` returns the view from
before the first presentation. Never simulate key presses to test it: the keyboard
focus is in the chat, and Esc there interrupts the session.

## Outside the constructors

`expert_tools`: `list` with a query, `describe` for the exact schema (`brief=true`: argument
names and types only), then `call` with nested `arguments`. `query` is a word of the tool name
or description or a category (`sketch`, `geometry`, `reference`, `view`, `export`,
`appearance`, `session`, `document`, `raw_api`, `measure`, `presentation`, `checkpoint`,
`features`; a word such as `boolean` or `loft` that is no expert tool answers
`not_an_expert_tool` with the helper or constructor to use; "save", "colour", "paint", "turntable", "video", "undo", "backup", "delete" and "health" also work). For colours see the Colours section;
transparency is `set_body_transparency`; see the
[expert routing example](reference/tools.md). Use the replacement of a `DEPRECATED` tool
(`get_job_result`, `execute_python_async` and `list_jobs` are replaced by
`wait_operation`, `execute_python` and `get_executor_status`). Raw COM uses
**metres**. For expert or raw local edits use `zoom_to` on the target before
editing and after its extent changes.

Before an expert or raw edit of a part that is hard to undo (redefining features, a
feature-changing `execute_python`) make a checkpoint:
`create_checkpoint(label, document_path)` copies a saved part in about a second; one with
unsaved changes goes through a silent SaveAs copy (up to a minute and a half on a part of
1500 features: `save_document` first); `execute_python(..., checkpoint=true)` makes one before the script
runs and a failed script names `restore_checkpoint(checkpoint_id,
discard_unsaved=true)` first in `recommended_actions`. A second checkpoint of an unsaved part
that did not change since the first (same update stamp, features, bodies, no colour written)
reuses it (`reused: true`). `list_checkpoints` shows the
last 10 of the part; a restore takes about a second and keeps the state it replaces
as a checkpoint of its own. Shape edits have `mode="revert"` instead.

The feature tree (category `features`):

- `feature_health` lists every feature with an error or a warning in one call, 0.1 s on
  860 features. `healthy` is false with errors, missing references or a warning this server
  has not reported before (`new_warnings`; the first report of a part counts all);
  `warning_count` counts all (a sketch that lost its plane is a warning). `bodies=true` adds
  the kernel check of every solid body (`kernel_faults`; `get_model_context` names faulty
  bodies too). A script that changes the tree
  gets the summary in its answer, a failed one too while SolidWorks answers; `save_document`
  says `SAVED_WITH_NEW_PROBLEMS` when the part gained problems.
- `delete_features(names)` deletes exactly the named features (a folder goes with its end
  tag, its features stay). Their dependents are listed first and refuse the call
  (`DELETE_CASCADE_REFUSED`) unless `allow_cascade=true`; a checkpoint and an `undo` call
  come with it. Kept colour rules repaint only the bodies the deletion changed
  (`colour_rules`, as for `execute_python`).
- Never delete with raw `DeleteSelection2(1)`: 1 is `swDelete_Children`, and that cost a
  car-body session its glass mirrors.
- Tree commands, each with a checkpoint, the bodies compared (volume within
  1e-5, faces, box), the health of the tree and an undo call: `suppress_features(names,
  state, dependents)` (a suppressed feature takes its dependents along; a body that comes
  back gets its own name again), `set_sketch_plane(sketch, plane)` (the repair of a sketch
  whose plane is gone; when a body would change it puts the sketch back and answers
  `GEOMETRY_CHANGED`, `keep_geometry=false` moves it on purpose), `group_features(names,
  folder)`, `reorder_feature(name, target, where)` (`REFUSED` before a feature it depends
  on), `rollback_to(feature | "end")`. Raw `EditSuppress2` and `ChangeSketchPlane` lose
  body names and check nothing.

A script stands in for a missing tool: the same kind of script a second time is a gap
to report ("When the tools fall short" above).

`execute_python` scripts (`model_api_lookup("python")` lists every helper):

- `script_path` runs a .py file under its own name, so a failure names the file and the line
  (`details.script_location`); `args` reaches it as `ARGS`. `namespace="session"` keeps its
  global names while the same part stays active; `register_helpers(paths)` runs helper files
  first in every call (`clear=true` empties the list: Kiro drops an empty `paths` list),
  `reset_namespace` drops the session. The server keeps the registered list on disk for a day
  and brings it back after its restart (`script.helpers_restored` in the first answer);
  `helpers=[paths]` runs helper files for one call only, after the registered ones. A
  `NameError` names the registered helpers, or says that none are registered.
- `print` shows in a `RUNNING` answer (the last 5 lines; `get_executor_status` the last 30) and
  `progress(done, total, label)` adds a fraction. The output comes back once, in `data.stdout`
  (more than 8 KB: its head and tail, the whole text in the file `data.stdout_path`); a
  failure is headed by its own code (`PYTHON_EXECUTION_ERROR`, not 999) and its traceback shows
  the script and helper frames only. The answer lists `changes`: bodies added,
  removed, renamed and changed (`bodies_changed_detail`: faces and how far the box moved; a move
  below 0.002 mm is round-off, not a change), and the feature count; `memory` gives the SolidWorks private GB and the
  warning once it is high.
- The tree of a large part: `feature_index()` reads names, types, positions and ids of
  every top-level feature in one walk (kept while the feature count stays);
  `with insert_at(before=name) as made:` rolls back before that feature, runs the block, rolls
  forward (also after an error) and names the new features in `made.names`. The server's own
  walks read the tree the same way: `list_features` of 819 features takes 1 s, not 34.
- The script runs inside `ISldWorks.CommandInProgress`, as builds do: a COM call of a
  large part costs about 0.3 ms instead of 4 (a walk of 819 features with ordinary reads: 1.1 s
  instead of 19). `command_in_progress=false` runs it outside. The SolidWorks window
  stays live in the scope: it answers, draws new features and takes the user's zoom.
- Helpers in mm: sketch points in model coordinates, `feature_data`, `select`, `combine`
  (refuses `NO_OVERLAP` before anything changes), `rename_body` (says when SolidWorks keeps the
  old name), `ray_cast` and `height_map` (1000 rays per native call, 10,000 rays in about 4 s).
  `typed(obj, "IFeature")` keeps the dispatch the object came with; for another interface of the
  same object (a sketch is also a feature) use `cast(obj, "IFeature")`.
- A cut or boss by hand: `extrude_checked(kind, sketch, end, depth, toward, draft, scope, expect)`
  tries the direction, draft and offset sides, the one along `toward` first, and keeps the first
  variant whose rays, volume change and body count match `expect`; the others are deleted again
  and the answer lists every attempt.
- A sweep by hand: `sweep_checked(kind, path, diameter= | profile=, scope=, merge=, name=)`.
  Never set `ISweepFeatureData.Path` alone: SolidWorks ignores it and sweeps along
  whatever sketch is selected (a tube along the axis of its hole: 6.7 mm3 instead of 114).
- A loft by hand: `loft_checked(kind, profiles, guides=None, scope=, merge=, name=,
  volume_tolerance=0.05)`. Between profiles on parallel planes a new lofted body holds
  at least the frustum of their areas (exactly it between similar sections, more between dissimilar
  ones: a rectangle 40 x 10 to a square 10 x 10 reads 1.07); a square lofted to itself turned 45
  degrees reads 0.90 of it and is refused as twisted (`VOLUME_OFF_SECTIONS`) unless
  `volume_tolerance` accepts it. A cut or a merged boss is not checked against the frustum. A 3D
  sketch of one closed contour is a profile too (no estimate).
- `name=` of `extrude_checked`, `sweep_checked`, `revolve_checked` and `loft_checked` gives the new
  body of an unmerged boss that name as its own (`result_body`): later cuts keep it. When
  SolidWorks refuses the name the answer has `body_rename` and `result_body` is the name the body
  has.
- A revolve by hand: `revolve_checked(kind, sketch, axis=None, angle=360, scope=, merge=, name=)`.
  Raw, a revolved cut needs `Merge=True` in `FeatureRevolve2` and the scope bodies
  take mark 1; the axis is the centerline of the profile or a reference axis, never a line of
  another sketch. Nested contours revolve by the odd-even rule (two concentric circles give a
  ring, `hole_regions`), and Pappus counts it so.
- A body without a name of its own is called after the last feature that changed it, and
  SolidWorks refuses a name a body carries elsewhere in the history (a consumed body, or this
  body at an earlier feature). `rename_body` reads the name back and goes through a temporary
  name of its own when that is the reason (`via`); give bodies you refer to names of their own.

Read only the reference relevant to the current need:

| Need | Reference |
|---|---|
| Shape choices, symbolic code and edits | [shape-programs.md](reference/shape-programs.md) |
| Choosing the shortest workflow | [workflows.md](reference/workflows.md) |
| Export acceptance and mesh diagnostics | [model-delivery.md](reference/model-delivery.md) |
| Expert routing and deprecated replacements | [tools.md](reference/tools.md) |
| Raster conversion | [vectorization.md](reference/vectorization.md) |
| Expert transactions, checkpoints or dialog recovery | [transactions-and-safety.md](reference/transactions-and-safety.md) |
| Typed COM and selection quirks | [patterns.md](reference/patterns.md) |
| Large freeform / reverse-engineering project, fragile feature chains | [freeform-projects.md](reference/freeform-projects.md) |
| Calibrated comparisons / expert export | [verification-and-export.md](reference/verification-and-export.md) |
| Live camera diagnostics | [working-view.md](reference/working-view.md) |
| A specific failure | [troubleshooting.md](reference/troubleshooting.md) |
