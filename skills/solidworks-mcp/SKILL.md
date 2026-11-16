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

## Tools

| Tool | Use |
|---|---|
| `get_model_context` | Start here: active document, revision, parameters, bodies with exact extents. `components=[names]` or `detail="full"` adds component records, `include_source=true` the embedded program. While another CAD operation runs it answers from its last live answer (`data.cache`) |
| `model_api_lookup` | Constructors, topics, examples; `model_api_lookup("cheatsheet")` is a 3 KB summary, `topic="all"` the whole reference in one call; `"templates"` and `"template:<name>"` for vetted joints |
| `execute_model_code` | `mode`: `analyze` (draft, no SolidWorks), `create`, `edit`, `revert`, `preview` |
| `compare_reference` | Model silhouette against a reference image or mesh, per orthographic view: draft before the build, `source="native"` before delivery |
| `probe_reference` | The reference mesh itself, COM-free, one numeric answer per call: `render` (shaded views, custom cameras, zone close-ups, the model beside it), `sections` (creases, slopes, crossings per station), `height_map` (relief, recesses and bumps with size and depth), `feature_lines`, `fit` (plane, sphere, cylinder, cone, torus), `components`, `symmetry` |
| `compare_mesh` | Built bodies against a reference 3D mesh (STL/OBJ/PLY) in 3D: distances both ways and clusters, plus what distances hide: turned faces (`ORIENTATION`), moved or missing edges (`CREASE_SHIFT`, `CREASE_MISSING`), faces uniformly off below the tolerance (`SUBTOL_SYSTEMATIC`), each with the program components there; `accept` for intended differences, `baseline="last"` for what changed |
| `section_reference` | One plane section of the built bodies and the reference mesh: distances and an overlay |
| `measure_reference` | Extents of single elements in a reference image; `color=[r,g,b]` for an element inside the figure |
| `inspect_model` | Numbers from the built bodies: only the checks you ask for — fits (`body_pairs`, with `fit_check`, `zone`, `local_minima`), sections, `printability={}`, `precision="tessellation"` (STL defects before export); `bodies=[names]` adds body facts |
| `observe_model` | Native views, close-ups (`components`), `cameras` for custom views, `fit="content"`, `color_by="body"`, `highlight=[components]` |
| `export_model` | Checked SLDPRT, STEP, one STL per body, manifest; `appearance=true` adds colours (STEP AP214, 3MF with body names) |
| `wait_operation` | Collect an operation that answered `RUNNING` |
| `get_executor_status` | COM-free: busy or quarantined, server version, SolidWorks memory, the MCP client and its wait limit |
| `reconcile_session` | Only for a quarantined session (unknown outcome) |
| `get_request_status` | Receipt of an earlier mutation by its key |
| `expert_tools` | Everything outside the constructors: `list`, `describe`, `call` |

Tools that take `document_path` activate that part or open it when it is closed.
The revision describes the content (program, parameters, features, solids), not the
spelling of the path, the view or the display.

## Draft first, build once

A native build takes minutes, a draft about a second.

1. `get_model_context`, then `model_api_lookup(topic="all")` once. Its `pitfalls`
   topic lists behaviour that otherwise costs a probe part. `*` marks keyword-only
   arguments. Helpers and loops work with the injected `model`; no imports.
2. Read the references as volumes and write the whole program with a few named
   parameters. For a typical joint start from a template: `model_api_lookup("templates")`
   lists them, `"template:hinge"` returns code that builds as written. Repeat a
   body with `model.pattern`, not a loop. Panels, recesses and panel outlines on a
   cylinder or sphere are one line each with `model.surface_panel`.
3. `execute_model_code(mode="analyze", code=..., draft_views=["front", "right"])`
   returns the predicted extents of every body, silhouette images and `warnings`.
   The draft evaluates every combine, mirror, pattern and placement on meshes: bodies
   with cuts have the extents of the built part (about 0.05 mm); only bodies built on
   native faces (`surface_patch`, `anchored_extrude`) are listed in `estimated`.
   The interpreter allows **512 components**, including consumed nodes, patterns,
   placements and Booleans; a `surface_panel` is one of them, a frame outline too.
   Check `component_count`, `max_components` and
   `remaining_components`; `model_api_lookup(topic="limits")` gives active limits.
   The 6.30.0rc1 fixture matrix passed on SOLIDWORKS 2026 SP2.1: 128/256/512 nodes
   across straight, curved, loft and lattice lifecycles. This covers the tested
   fixtures; inspect each new native model and heed memory warnings. Nested patterns
   also have an expanded-complexity warning and a
   separate draft point budget; shared arrays count once, transformed copies separately.
4. With reference images call `compare_reference(image_path, view, code=...,
   height_mm=...)` per orthographic view: IoU, a table of left/right extents per
   height level with deviations in mm (worst first) and an overlay. With a reference
   mesh pass the mesh as `image_path` (and `transform`): the server renders its
   silhouette in model coordinates. Correct the reliable proportion mismatches. Do not
   loosen tolerance to pass the draft; keep the agreed tolerance for the final check.
5. `mode="create"` with a **new absolute .SLDPRT path**. Read the returned
   Front/Right/Isometric views and the warnings.

Do not build probe parts to learn extents or proportions. Tracing, measurements
and extra preflight calls are not a prerequisite to the first volume.

## Warnings in analyze, create and edit answers

| Warning | Meaning | Do |
|---|---|---|
| `NEAR_COINCIDENT_CUT` | A cutter face stops `gap_mm` (under 0.3 mm) short of a parallel face of its body: the native body keeps a skin that thin or fails to build. Names the cutter (`component`, `line`), `body`, `cut` and `target_component` | Move or extend the cutter past the face before building |
| `TUBE_BEND_TOO_TIGHT` | A tube path bends tighter than the tube is thick; the sweep may build and then fail when a parameter scales the model | Spread the named path points or reduce the radius before building |
| `SURFACE_PATCH_WIDE_MASK` | A mask almost as wide as its curved host: slivers, and pocket and insert end at the same plane | Narrow the mask or use template `curved_inlay` |
| `NATIVE_BODY_INVALID` | The kernel rejects a built body; `export_model` will refuse it | Change the named components or revert |
| `UNION_DISCONNECTED_PREDICTED` | The drafted inputs of a single-body union do not touch (`groups`, `gaps`): the native combine fails minutes later | Bring them into contact, add a bridge, or raise `expected_bodies` |
| `FILLET_EXCEEDS_GEOMETRY` | A fillet or chamfer is at least half the thinnest extent of its body (every edge) or the whole extent (a loop): it cannot build | Use `largest_suggested_mm` or round fewer edges |
| `FILLET_ROOM_TIGHT` | A face of the drafted body is narrower than twice the fillet; often still builds | `mode="preview"` with `components=[name]` decides in seconds |
| `SOLIDWORKS_MEMORY_HIGH` | SolidWorks keeps memory from every rebuild; above 10 GB a create or edit restarts it first (`SOLIDWORKS_AUTO_RESTARTED`) | Save, then `expert_tools` → `restart_solidworks` |

`preview_hint` in an analyze answer names the bodies the draft only bounds
(`estimated`): `mode="preview"` with those `components` builds them natively.

## Errors

The domain code is the error (`Error Code: SECTION_ORDER`, `error_name`). Errors of
the program carry `fix: "code"` and name the place: `component`, `line` (and
`call_line` inside a helper the program defines), `source_line`, and what is wrong
(station and values for `SECTION_ORDER`, crossing segments and point for a crossed
outline). Python errors in the program answer `PROGRAM_EXCEPTION`/`PROGRAM_SYNTAX`
with the line. Errors of the document state carry `fix: "state"`. Follow
`recommended_actions`.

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
  three edits back.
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
- `validation="fast"` checks the kernel health and extents of the changed bodies
  only (the answer lists those bodies): use it while iterating, the default
  `full` before delivery.
- `model.copy(name, component)` is a second copy of a component (its recipe is
  built again under new names); `model.split(name_in, name_out, component, cutter,
  outer_cutter=...)` cuts a removable part out of a body, with a clearance when the
  outer cutter is one clearance larger. `combine` takes `union`, `difference` and
  `intersection`. Programs may use `while`, `sorted`, `any`, `all`, `set`,
  `isinstance`, `tan`, `hypot`, `radians`, `degrees` (these follow parameters) and
  `atan2`, `asin`, `acos`, `floor`, `ceil` (numbers only).

## Check

`inspect_model` answers a concrete geometric question with exact extents and
returns only the checks asked for (`bodies=[names]` adds body facts);
`body_pairs` checks a fit without helper sketches, e.g.
`{"id":"neck","a":{"body":"Torso"},"b":{"body":"Head"},"min_clearance_mm":0.2}`.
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
and names the defect places. For a printed part add `printability={}`: whether the
assembled model stands on its base (`support.stable`, `margin_mm`,
`tip_angle_deg`, `near_resting_bodies` with their gap) and the thinnest wall of
every body; `thin_spots` gives place, thickness and area, `sharp_edge_area_mm2`
the wedges at edges (never a failure). Options: `contact_tolerance_mm` counts
bodies within that gap of the plate (a print clearance, edge contact);
`accept: [{body | component | bbox, min_mm}]` moves intended thin relief at least
`min_mm` thick to `accepted_spots`. `precision="delivery"` adds kernel and feature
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
camera; `cameras=[{"name", "direction", "up"}]` adds custom views — `direction`
looks from the eye into the model: front `[0,0,-1]`, front-left (eye at -X)
`[0.55,-0.22,-1]`; a positive Z looks from the back. `fit="content"` crops empty
margins, `color_by="body"` and `highlight=[components]` add images coloured from
the tessellation (the part is not changed), `flat=true` gives predictable file
paths. The compiler frames completed components by itself.

## Reference mesh (reverse engineering from STL)

- `transform` places the mesh in model coordinates: `{translate, rotate_deg,
  scale}` or `{matrix}`. A Z-up mesh with its front toward -Y needs
  `rotate_deg: [-90, 0, 0]`; `align="translation"` fits the remaining shift and
  reports it in `fitted_alignment` (add it to `translate` for later calls).
- Study the reference before writing the program and when a remark comes in:
  `probe_reference(mode="sections", sections={"axis":"Y","from":180,"to":206,"step":2}, zone=...)`
  gives per height the creases (`at`, turn) and the straight runs with their slope
  (a bevel, a taper); `mode="height_map"` with a `zone` and `direction="+Z"` finds
  recesses and bumps with their extents and depth (a camera window, a panel);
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
- About 20-40 s for a 300-component part against a 500k-triangle mesh.

## Deliver

`export_model` to a **new directory**, or with `replace=true` over its own
earlier delivery. Bodies are written as `stl/<BodyName>.stl`. It checks
native/STEP/STL structure and preserves the source. Likeness, parameter cycling,
clearances and print readiness need the checks above. Strict STL validation is
the default; a body that fails is tessellated twice more with other chord
settings before the export refuses it. Read the delivery reference before opting
into mesh cleanup. `appearance=true` writes a coloured STEP (AP214) and
`model.3mf` whose objects carry the body names; system options are restored.

## Colours

- In the program: `model.appearance(component, (r, g, b) or "#rrggbb",
  surface_kind=None, bbox=None)` colours the faces that component made (and what it
  consumed) after every create and edit; later calls win; mirrored bodies copy the
  colour of the mirror-image face. Colours rebuild nothing.
- On any open part: `expert_tools` → `set_face_colors(rules=[{rgb, component |
  body | feature, surface_kind, bbox}])` in one call, or `set_body_color` with
  `colors={"Torso": [46,48,52], ...}` for whole bodies (their faces too: a face
  colour wins over a body colour in SolidWorks). Then `save_document`.
- A component consumed by a Boolean (a cutter such as `Slot`) owns no face of the
  result; its rule takes the faces of the consuming body inside its drafted box
  (`matched_in_draft_box`). `rules_without_faces` names rules that coloured nothing.
- In `execute_python`, `face.MaterialPropertyValues = [...]` is written as a VT_R8
  array and read back (a plain list stores garbage on SW2026); `set_rgb(obj, rgb)`,
  `faces(body)`, `save_as_copy(path, prefs)` and `swconst.<name>` are available.

## Long operations

How long one call may wait depends on the MCP client (`get_executor_status`:
`client.transport`). On this machine the server is registered in the Claude
desktop app: its bridge (`local-agent-mode-*`) cuts every call at 60 s whatever
the progress and restarts the server, so a call waits at most 45 s. With Claude
Code as the direct MCP client (`claude-code`) a call waits up to 10 minutes; any
other client gets 45 s unless listed in `SOLIDWORKS_MCP_LONG_WAIT_CLIENTS`. A longer operation answers a
short `status: RUNNING` with an `operation_id`: call `wait_operation(operation_id)`
until it returns the original result, then continue with its revision. This is not
an error; do not retry and do not reconcile. **Never ask for a longer wait**
(`wait_sec`, `execution_timeout_sec`) unless `client.long_waits` is true.
Meanwhile other CAD tools answer `CAD_SESSION_BUSY`; `get_model_context` answers
from its cache.

Typical on a 297-component, four-body part (6.31.0rc1): edit with
`observe=false` 26-36 s (rebuild 18 s), revert seconds, `inspect_model` with three
pairs and printability 28 s, delivery precision 7 s, native silhouette 1 s, export
about 60 s (two calls), `compare_mesh` 20-30 s, analyze 2-6 s.

## Repeating a call

Mutations carry a receipt (`request_receipt`); the key is derived from document,
starting revision and payload unless `idempotency_key` is given.

| Situation | What the same call does |
|---|---|
| It succeeded and the document is still in that state | Answered from the receipt (`replayed: true`), nothing runs |
| A create failed and left no file, or the part was deleted | Runs again (`attempt: 2`) |
| The edit was undone with `mode="revert"` | Runs again |
| The edit failed | Not executed again; the message says so. Change the program or pass a new `idempotency_key` |
| The document changed to another state | `IDEMPOTENCY_STATE_CHANGED`: read the current revision and use a new key |

## Session care

- Other models and MCP clients use the same server without this skill:
  `model_api_lookup` topics `workflow`, `mesh_reference` and `appearance` carry this
  guidance. `SOLIDWORKS_MCP_SCHEMA_PROFILE=portable` serves schemas in a strict
  subset (automatic for Gemini clients), `SOLIDWORKS_MCP_INLINE_IMAGES=0` sends view
  files instead of images; `get_executor_status.client` shows both.
- Only a quarantined session (`get_executor_status`: `quarantined: true`) has an
  unknown outcome: resolve it with `reconcile_session(operation_id)` before
  another mutation; do not bypass it with a new request key. With
  `owner_alive: false` first run `expert_tools` → `restart_solidworks`.
- `restart_solidworks` refuses while unsaved documents are open and does not
  reopen documents; the next tool call with `document_path` opens the part.
- `server.code_changed_since_start: true` means the MCP process is older than
  the code on disk: ask the user to reconnect the MCP server.
- Failed calls carry `recommended_actions` with the exact tool and arguments to
  run next. Unknown modal dialogs are not auto-confirmed.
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

`expert_tools`: `list` with a query, `describe` for the exact schema, then `call`
with nested `arguments`. `query` is a word of the tool name or description or a
category (`export`, `appearance`, `session`, `document`, `raw_api`, `measure`,
`presentation`; "save", "colour", "paint", "turntable" and "video" also work). For colours see the Colours section;
transparency is `set_body_transparency`; see the
[expert routing example](reference/tools.md). Use the replacement of a `DEPRECATED` tool
(`get_job_result`, `execute_python_async` and `list_jobs` are replaced by
`wait_operation`, `execute_python` and `get_executor_status`). Raw COM uses
**metres**. For expert or raw local edits use `zoom_to` on the target before
editing and after its extent changes. Read only the reference relevant to the
current need:

| Need | Reference |
|---|---|
| Shape choices, symbolic code and edits | [shape-programs.md](reference/shape-programs.md) |
| Choosing the shortest workflow | [workflows.md](reference/workflows.md) |
| Export acceptance and mesh diagnostics | [model-delivery.md](reference/model-delivery.md) |
| Expert routing and deprecated replacements | [tools.md](reference/tools.md) |
| Raster conversion | [vectorization.md](reference/vectorization.md) |
| Expert transactions or dialog recovery | [transactions-and-safety.md](reference/transactions-and-safety.md) |
| Typed COM and selection quirks | [patterns.md](reference/patterns.md) |
| Calibrated comparisons / expert export | [verification-and-export.md](reference/verification-and-export.md) |
| Live camera diagnostics | [working-view.md](reference/working-view.md) |
| A specific failure | [troubleshooting.md](reference/troubleshooting.md) |
