# Changelog

[Project overview](README.md) · [Current tool reference](docs/tools.md)

## 6.46.0rc68: large models faster, mechanisms, shared geometry, pictures, print sets

**Restart every session of the server together.** A part saved by this version carries a
record of version 3, which older servers do not read; parts of older versions stay
readable and editable.

Speed and size:

- The checks of an assembly measure the nearest pairs of bodies first, stop at the
  distance asked for and keep the results of parts that have not changed: all
  interferences of an assembly of 40 components take 112 s instead of 2130 s, 5.5 s when
  repeated. Clearances between meshes are exact, for open meshes too.
- An edit takes its old features out in one step: a groove of a hull of 929 features is
  changed in 133 s instead of 266 s. A straight outline that follows no parameter is drawn
  with plain sketch lines: twelve prisms of 26 sides build in 16 s instead of 120 s
  (`SOLIDWORKS_MCP_PLAIN_LINES=off` draws curves by formula as before).
- Up to **1024 components** in a program, 64 sections of a loft and 64 points of a path;
  the record in the part takes about half the space. `SOLIDWORKS_MEMORY_FORECAST` names,
  before anything is built, the components that will take gigabytes of SOLIDWORKS memory.
- One call waits 115 s in the Claude desktop app (from version 19.39161 on) and up to 170 s
  when it asks; it was 45 s.

Assemblies and mechanisms:

- New checks: `asm.check.path` (several joints together, or a component along no single
  axis), `insertion` (can the part be put in), `access` (does a screwdriver reach the
  screw), `seating` (what every component rests on), `passage` (does a wire go through),
  `free_map` (which positions of two joints are free) and `motion(mate=..., values=...)`
  for a closed chain driven by one of its mates. `asm.pose` names positions,
  `asm.joint(kind='screw', lead=)` and `asm.mate.gear` are new.
  `inspect_model(checks=...)` runs the same checks on an assembly without a program.
- A changed part is tried in its assembly before it is built: `analyze` with
  `document_path`, `part_programs={component: file}` and `poses=[...]`.
- `drive_mate` moves an open assembly by one mate, shows every step and puts it back;
  `route_hose` gives the shape of a hose between two ports.
- The mates of a create or an edit are made together with one rebuild. `create` with
  `replace=true` works on assemblies, and on parts that open assemblies or drawings hold;
  `rebuild_references` renews the documents that use a changed part.

Shape programs:

- Geometry shared by several parts: `model.include(file)` with `model.only(...)`,
  `model.grow(component, mm)`, `model.piece(...)`, and
  `asm.part_from_program(from_part=, keep=, clearance=)` for a removable piece.
- New constructors: `model.channel`, `model.groove_run`, `model.on_surface`,
  `model.surface_holes`, `model.sweep`, `model.torus`, `model.scale`, `model.part_color`.
  `revolve` takes an outline, any axis and an angle, `loft` outlines, `pattern` a free axis
  or a curve, `mirror` a `model.plane`, `extrude` a slanted direction, islands and
  `keep_radius`; fillets and chamfers take two sizes; threads take several starts, play
  and a lead-in; pipes are cylinders and tori in every plane.
- `combine` takes several targets. A crumb of no thickness a cutter leaves is deleted and
  named (`BOOLEAN_CRUMB_DELETED`). The copies of a pattern keep their names from build to
  build.

Edits, history and answers:

- A `create` that fails late keeps what it built beside the output path; `create` with
  `resume=true` goes on from there. The expert tool `history` lists the kept states with
  their dates and pins one for good; `mode="revert"` with `to=` restores it.
- An edit may remove parameters, and rebuilds the first body of a part in place.
- Every refusal the program causes says so (`fix: "code"`, with the line where one is
  known); a misspelt constructor, argument or name comes back with the right one
  (`did_you_mean`).
- More is told before the build: `CUT_REMOVES_NOTHING`, `CUT_SPLITS_BODY`,
  `CUTTERS_TOUCH_ALONG_EDGE`, `UNION_INPUTS_TOUCH`, `FACE_MISS`, `SURFACE_CURVES_CROSS`,
  `CHAMFER_EDGE_TOO_FLAT` and others (topic `warnings`). Fewer false alarms: the room of a
  fillet is what SOLIDWORKS allows, and a cutter that ends in a corner a fillet takes away
  is no `NEAR_COINCIDENT_CUT`.
- A skin SOLIDWORKS joins one corner off is refused with the place
  (`SECTION_MATCH_SHIFTED`), and the mesh of every body an edit changed is checked at once
  (`MESH_NOT_MANIFOLD`).

Pictures, photographs and meshes:

- `observe_model` on an assembly takes `hide`, `opaque`, `explode`, `section`, `labels`,
  `pose` and `compare_with` (another model, a program or an earlier state beside it); the
  model does not change.
- Without SOLIDWORKS: `solve_camera`, `overlay_model` and `photo_to_model` lay a photograph
  on the model, `blueprint` a scanned drawing; `mesh_geometry` reads outlines, holes and
  stations of a mesh as numbers for a program; `print_check` finds thin walls and narrow
  slots of a part, a draft or an STL.
- `compare_mesh` takes several reference meshes and measures exact distances to the true
  curved faces of the model.

Print and delivery:

- `export_print_set` keeps one folder of print files for a set of parts and writes only
  what changed; `identify_print` says which parts in which versions lie in a slicer
  project; `pack_and_go` copies an assembly with everything it refers to, still editable;
  `set_part_color` colours whole parts.
- The printability check of a hull of 89 000 facets takes 6 s instead of 111 s. An export
  waits out a file another program reads, `step=false` leaves the STEP out, and a part
  changed by hand since its last edit is named with the features that differ
  (`PART_CHANGED_BY_HAND`).

Several sessions:

- A CAD call during another one answers `QUEUED` and runs by itself instead of failing with
  `CAD_SESSION_BUSY`; `cancel_operation` takes it out or stops a long check.
  `session_lease` holds back every changing call without its token.
- SOLIDWORKS takes an open document by its file name alone, so an assembly could get the
  parts of a copy of the project in another folder. This is refused now with the documents
  to close (`DOCUMENT_NAME_TAKEN`, `COMPONENT_OTHER_FILE`).
- The revision of an assembly no longer changes because SOLIDWORKS rebuilt it. The caches
  of the server stay within `SOLIDWORKS_MCP_DRAFT_CACHE_MB` (512); an idle server gives
  the memory of a heavy draft back.
- Fixes: the first call of a fresh server that loaded a part of SciPy could stand still for
  minutes; a request refused before anything changed runs again once the reason is gone.

## 6.46.0rc66–rc67: feature tree folders from the program, edits that keep the tree

- `model.folder('Body')` puts the components made after it into the folder Body of
  the FeatureManager tree until the next `model.folder`; `'Wheels/Front'` is a
  subfolder, `model.folder(None)` ends it, and `model.folder('Lamps', [lamp_l,
  'LampR'])` places listed components wherever they are made. A plane or outline no
  folder names follows the components that use it. Folders change no geometry and no
  program hash. `analyze` lists the folders; a folder whose components do not follow
  one another in the program becomes pieces `Name`, `Name (2)` (`FOLDER_SPLIT`, with
  the line), and a folder named like a component is refused (`FOLDER_NAME_TAKEN`).
- `create` makes a folder around the features of each folder's components. After
  every create and edit the folders follow the program without moving a feature: a
  program folder that does not hold exactly its components is deleted (its features
  stay) and made again (`folders: {kept, made, deleted}`), also around subfolders
  that stay.
- A topological edit builds every new or rebuilt component where a fresh create puts
  it: right after the component before it in the program, inside its folder
  (`placement`), and a component moved in the program order is built again at its
  new place (`moved_components`; `analyze` with a patch names it in `would_move`). A
  component that is built again keeps its name, type, place, folder, body name and
  colour. A tree that earlier edits left out of program order keeps building at the
  end (`placement: end_of_tree`); `create` with `replace=true` restores it.
  `SOLIDWORKS_MCP_BUILD_IN_PLACE=off` builds at the end as before.
- A folder made by hand no longer stops an edit: folders are left out of the
  `EXTERNAL_FEATURE_CHANGE` check.

## 6.46.0rc60–rc65: assembly print by bodies, pockets and 60-degree threads, faster edits

- Print projects: an assembly prints body by body. Every body of every component
  instance is an object coloured and ruled by the program of its part (a `print_group`
  is one object per instance), placed as its instance for the Assembly view.
  `model.print_option(..., plate=)` puts several options on one OPTION plate,
  `replaces` may name bodies of other parts of an assembly, and `down=(x, y, z)` sets
  the side of an option object that goes onto the bed, as in `print_group`.
  `print_settings.colour_tolerance` (12, an RGB distance) prints shades of one colour
  with one filament (`colours_merged`). A part whose bodies touch (an inlay, striped
  inlays) is checked and written body by body in an assembly export.
- Shape programs: `model.thread(..., profile='v60')` sweeps 60-degree flanks
  (`THREAD_FLANKS_TOUCH` names the deepest profile that fits) and `profile='cosmetic'`
  adds a SOLIDWORKS cosmetic thread. In an assembly program `asm.pocket(host, tool,
  depth, clearance=0.25, up='Y')` cuts the footprint of a tool part into the bodies of
  a host part and cuts it again when the tool changes or moves (`pockets`,
  `POCKET_NO_EFFECT`).
- Faster edits: the draft keeps the solid of every component by the program up to it,
  so an edit drafts again only what changed and what follows
  (`draft.reused_components`); the interior scans and outline checks of large parts are
  vectorized and kept, and the edit of a part of 328 masonry extrudes took 29 s instead
  of 92 s. The meshes that draft parts without a program are kept from one 3MF of their
  document: 9 s instead of 97 s for a part of 16 000 faces.
- Assemblies: an edit, or `analyze` with `document_path`, that moves a component drawn
  by a mesh (a bought part) while no check measures it answers
  `MESH_COMPONENT_UNCHECKED` with how far it moved. The document a call finds active is
  active again after an assembly edit that rebuilds its parts.
- `compare_mesh`: where model bodies touch, a section is read on the outline of their
  union, as the reference skin shows them, so a turret on its base or a flush inlay no
  longer reports `CREASE_MISSING` and `CREASE_EXTRA` at edges the skin does not have.
- Fixes: a definition edit of a part built before 6.46.0rc58 no longer fails with
  `TOPOLOGY_CHANGE_REQUIRED`; the edit and revert of a copied part answer and record
  the path the part is at, not the one it was created at; a server process that loaded
  an older module before the code changed on disk keeps answering assembly programs.

## 6.46.0rc56–rc59: print files, meshes in the checks, new constructors for printed details

- Print files with every delivery: `export_model` writes `print/stl/<body>.stl` in print
  orientation (bottom on z = 0, long side along X) and, with Bambu Studio installed, a
  project for the printer chosen there: one filament per colour, plates by colour,
  multi-colour objects on AMS plates, options on plates of their own, a plate preview
  and a read check; `print_settings.bambu_check` opens and saves it with the Bambu
  Studio command line in a 4 GB / 180 s job. In a program: `model.print_settings`,
  `model.print_group`, `model.print_option`. Another nozzle of a bundled printer gets a
  template derived from the bundled one and the system printer preset.
- Meshes of bought parts: `import_file` takes STL, 3MF, OBJ and PLY, cleans the mesh
  (welds, degenerate and repeated facets, normals), imports it without dialogs and keeps
  `<part>.mesh.stl` beside the part. Assembly checks (`clearance`, `no_interference`,
  `motion`) and `analyze` measure such a component by its mesh (`mesh_components`,
  `draft: mesh`); a component nothing can measure fails the checks that need it
  (`UNMEASURED`).
- Assemblies: overlaps name their pairs of bodies with volume and box, `internal=True`
  checks the bodies inside a multibody component; `asm.mate.hinge_angle` makes a signed
  hinge range an angle limit mate on a plane that keeps it on one side of 0 and 180
  degrees (`HINGE_RANGE` names the port turn that fits); motion checks count from the
  start pose of the program; `body_pairs` take parts of subassemblies; mated components
  keep their start pose; an assembly that SOLIDWORKS opens without a part file is opened
  with its load errors named.
- Joints inside one multibody part: `inspect_model(motion={joints: [...]})` sweeps
  bodies about ports or axes, children riding on their parents. `compare_mesh` and
  `compare_reference` take an assembly or a part with `documents=[...]` in one
  coordinate system.
- Shape programs: `model.pipe` (straight runs with tangent bends, one sweep),
  `model.helix` and `model.thread` (round-profile threads), `model.relief` (brick, tile
  and line joints), `model.pattern_inlay` (a pocket and the coloured stripe bodies that
  fill it), `model.footprint` (the outline of another part's bodies for a pocket,
  `FOOTPRINT_SOURCE_CHANGED` when that part changes); `create` with `replace=true`
  rebuilds a part a program made (revert brings the old one back); comparisons of
  parameters decide branches when the program runs (`BRANCH_FIXED_AT_BUILD`).
- Checks and warnings: printability takes `up` as any signed axis, `up_direction` or
  `up_by_body` and lists short ceilings held on both sides as `bridges`; the draft warns
  of unions that touch only along an edge (`NON_MANIFOLD_EDGE_PREDICTED`) and of extrude
  end checks in doubt; `plane_cut` and `half_space` cut the whole body by default; a
  changed `code_path` file is a new request.
- Documents and sessions: `close_document`, `save_document` and `export_file` work on
  the document of `document_path` and keep the active one active; a document never saved
  is closed by a title of its own; `import_file` of an assembly STEP saves the assembly
  and its parts in a folder it makes; changes made by another client between two calls
  come back as `foreign_activity`; `probe_reference` reads GLB scenes (nodes, planes,
  centerlines, outlines, `fit_size_mm`).

## 6.46.0rc53–rc55: folders in the feature tree, a safe forced restart, shorter help

- Feature tree folders are folders: `get_feature_status` answers `kind: folder` with its
  members (the end tag as `folder_end_tag`) instead of a dead feature;
  `delete_features` deletes a folder with its end tag and keeps its features (`folders`
  in the answer and the dry run; an end tag named alone is `FOLDER_END_TAG`);
  `suppress_features` lists what a suppressed folder holds as `in_folders`.
- The SOLIDWORKS save reminder, an untitled notification at the bottom right of the
  screen, no longer counts as a blocking dialog (`MODAL_DIALOG_BLOCKING`); a real
  dialog, or any window while the main frame is disabled, still blocks.
- A thread that `restart_solidworks(force=true)` leaves behind touches nothing when its
  call returns: script output is captured per thread instead of swapping the process
  streams, so a late script can no longer print into the MCP stdio stream (which made
  the client restart the server), and the thread restores no SOLIDWORKS option, view
  state or `CommandInProgress`; options it had changed are restored by the next call.
  The idle time of the stuck detection starts at once, so an idle SOLIDWORKS is
  suspected on time.
- Help texts: the `workflow` topic, the hint of the `index` topic and the
  `model_api_lookup` description send agents to `cheatsheet` (3 KB) and `pitfalls`
  first instead of `topic='all'` (about 135 KB). The `workflow` topic repeats the print
  rules: FDM with a 0.4 mm nozzle unless told otherwise, every piece in its print
  orientation and within the bed, support for faces looking down more than 45° and
  for long bridges.
- Companion skill: a new section "Keep the feature tree readable" (names by area,
  scripts that add three or more features end with a folder for their detail, no
  manual folders in parts made by a shape program, assemblies) with "Folders: one per
  detail" in `reference/patterns.md`; a new section "Functional and printed parts";
  `cheatsheet` and `pitfalls` first; which words mark a requirement and which only
  advice; the draft order; surfaces from few curves; a narrower rule on editing
  upstream sketches; version marks removed from the guidance.

## 6.46.0rc52: an automatic restart limit that follows the machine

- The memory guard restarts SOLIDWORKS before a build when it holds more than a limit
  and at most one document is open. The limit was a fixed 10 GB; it is now half the
  physical memory, at least 4 and at most 24 GB (10 GB when the physical memory cannot
  be read), so smaller machines restart earlier and larger ones later. The memory
  warning `SOLIDWORKS_MEMORY_HIGH` now comes no later than the restart.
- `SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB` still wins: a number sets the limit (`10` keeps
  the old behaviour); `0`, `off`, `none`, `false` or an empty value turn the restart
  off; `auto` keeps the adaptive limit. Any other value keeps the adaptive limit and
  says so (`invalid_environment`); before, it failed every build with
  `SOLIDWORKS_AUTO_RESTART_FAILED`. The variable is read when the server starts.
- `memory` in `get_executor_status`, `get_model_context` and create and edit answers
  shows `auto_restart_above_gb` and `auto_restart_source` (`physical_memory`,
  `environment`, `off`, `fallback`, `invalid_environment`);
  `SOLIDWORKS_AUTO_RESTARTED` and `SOLIDWORKS_AUTO_RESTART_SKIPPED` carry
  `limit_source`.
- No restart loop: SOLIDWORKS above the limit again with less than 1 GB of growth since
  an automatic restart is not restarted again (`SOLIDWORKS_AUTO_RESTART_SKIPPED` with
  `after_restart_gb` and the advice to raise the limit).
- Every decision of the guard is one INFO line of the server log, and a guard turned
  off writes only a DEBUG line; the unit tests no longer write guard lines to the real
  server log. An assembly program keeps the guard note on each part it builds
  (`memory_guard`).

## 6.46.0rc1–rc51: assemblies, checked operations and import

### Assemblies

- Active assemblies: every tool either works on an active assembly or answers
  `ASSEMBLY_NOT_SUPPORTED` before it reads or changes anything; `feature_health` reports
  the components and mates, missing files, over-defined and unsolved components.
- Reading and placing: `get_model_context` reads an assembly (components with their
  placement in mm and degrees, mates, a revision that follows the content of the part
  files); script helpers add, place, move and fix components and measure interference
  and clearance (`model_api_lookup("assembly")`); a script answer names the components
  it changed, and `observe_model` shows every component or a close-up of some.
- New expert tool [`split_part_to_assembly`](docs/tools.md#split_part_to_assembly): a multibody part becomes part files and an
  assembly in place, body names and face colours kept; each part file holds copies of
  its own bodies only, with no external reference (`link="derived"` keeps a live link
  instead). `inspect_model` checks the interference of every pair of components and the
  clearance between two.
- Assembly programs in `execute_model_code` (`asm = assembly(name)`, `asm.part`,
  `asm.define`, `asm.place`, `asm.check.*`) are analyzed without SOLIDWORKS, created in
  one call, edited with the fewest native changes and reverted.
- Ports and mates: `model.port` in a shape program and `add_port` in a script; mates of
  named planes, axes and ports (`asm.mate.coincident`, `concentric`, `parallel`,
  `perpendicular`, `distance`, `angle`, `lock`), each checked against its intent and the
  mates before it and rolled back when it fails (`MATE_FAILED`); `analyze` measures them
  without SOLIDWORKS; script helpers `mate`, `mates` and `free_motion`.
- More mate kinds: points of parts (`c.point`, the script helper `add_point`), limit
  distances and angles (`asm.mate.distance(..., min=, max=)`, `asm.mate.angle(...,
  min=, max=)`) and width mates (`asm.mate.width`), checked and rolled back like the
  other mates; `mates()` reads the limits back. Mechanical mates (gear, cam, slot and
  the like) are not made.
- Subassemblies and motion: an assembly can be a component of another (its parts named
  `sub-1/part-1`) with a port of its own (`asm.port`); `asm.pattern` and `asm.mirror`
  add independent instances; `asm.joint` with `asm.check.motion`, and
  `inspect_model(motion=...)` on any open assembly, turn or slide components without
  moving the model and answer the margin, the closest position and the first contact
  with its pair; `analyze` predicts the motion on draft solids.
- Top-down design: `asm.parameter` and `asm.part_from_program` build parts by their
  shape programs with values from the assembly; an edit rebuilds only the parts whose
  program or values changed, makes broken mates again and reports what changed in the
  checks (`baseline`); `asm.master` adds a skeleton part whose parameters, planes and
  ports drive the rest; `edit_component` edits a part in the context of the assembly.
- `export_model` delivers assemblies with subassemblies: STEP checked against its
  instance records, one STL per part in that part's own coordinates, 3MF with instances
  and colours, and a manifest. The script helper `set_flexible` makes a subassembly
  instance flexible or rigid and solves it again in place when SOLIDWORKS leaves it
  unsolved.

### Checked operations

- `sweep_checked` sweeps a boss or cut along a sketch or a curve feature (a helix, a
  curve through points) with a round profile or a profile sketch, checks the volume and
  rays against the path (a sweep along another sketch is deleted again) and, when
  nothing builds, names the tightest bend and the pieces of the path that fail.
  A curve feature is sampled along its edges, so a composite curve is a valid path;
  the script helper `composite_curve` joins sketches, sketch segments or edges into
  one curve and refuses a curve that dropped some of them (`PIECES_DROPPED`).
- `revolve_checked` and `loft_checked` revolve and loft bosses and cuts with volume
  checks (the profile area swept about the axis; the frustum of the sections as a lower
  bound), delete a wrong or twisted result again and name why nothing was built;
  `revolve_boss(cut=true)` makes a revolved cut.
- `extrude_checked`: `merge=<body>` joins one body, a guard refuses a variant that
  changes other bodies or adds bodies (`OTHER_BODIES_CHANGED`, `NEW_BODIES`), an end can
  be a reference plane, and the diagnosis names profile points lying on edges of the
  target (`PROFILE_ON_TARGET_EDGES`).
- `insert_and_pocket` for multi-colour 3D printing: an insert cut out of a copy of the
  host along an outline of lines, arcs and splines, down to a depth, a sheet, a plane or
  an offset of a curved host surface, and its pocket with a wall clearance (0.10 mm by
  default), also through several host bodies; insertion, gaps, thickness, overlap and
  kernel faults are checked, and a failure rolls everything back. `insert_fit` runs the
  same checks on any pair.

### Feature tree

- New expert commands `suppress_features`, `set_sketch_plane`, `group_features`,
  `reorder_feature` and `rollback_to` (also script helpers): each takes a checkpoint,
  compares the bodies before and after, reports the health of the tree and an undo
  call; with `keep_geometry` a change of the bodies is undone (`GEOMETRY_CHANGED`, the
  error says whether the part was restored).

### Sketches, surfaces and features

- `with sketch(plane | face, name) as s:` draws in model mm (lines, arcs, circles,
  ellipses, splines, centerlines, offsets) and answers regions, contours and open ends;
  `plane(name, base=, offset=)` makes a plane offset from a plane or a planar face on
  the side asked for.
- `edges()` finds the edges of a face's loops, the convex or concave edges and tangent
  chains; `fillet` takes a radius at every vertex (read back and measured on the
  fillet), and `full_round` rounds the top of a rib.
- `mirror_bodies` mirrors bodies under names of their own, each checked against its
  source by volume and centroid; the `changes` of a script name a body that lost its
  name to a feature (`name_lost`, with the call that gives it back).
- Sheet edits: `extend_surface` up to a plane, sheet, face or point, `move_face` turns a
  face about an edge or axis, `trim_surface` trims with several tools in turn, and
  `fill_surface(curvature_to=...)` makes a curvature-continuous patch with its
  continuity measured (`CURVATURE_NOT_MET` deletes it again).
- Script helpers `split_line` (a sketch projected onto given faces or the faces rays
  from the sketch meet, the bodies keeping their names), `skin_from_rays` (a boundary
  sheet through ray hits on a body, `offset` mm out, with its fit measured between the
  rays) and `move_face(up_to=...)` (faces moved up to a plane, a face or a sheet, with
  an offset).
- Two workarounds for operations SOLIDWORKS refuses through its API: `trim_mutual`
  trims sheets against each other from single trims and sews the kept pieces, checked
  by area, kept points and shared edges (`WRONG_PIECE` and `NOT_SEWN` delete what was
  made); `fillet(..., split_edges=True)` turns the points of a variable radius into
  vertices with split lines first, so the radius between the vertices of an edge holds.
- Colours: `set_face_colors` reads only the bodies its rules can colour (by body,
  feature, box or outline), and a kept `inside_outline` rule paints again the faces a
  change uncovered under its outline; it names mirror and pattern instances whose
  colours SOLIDWORKS copies from their seed at every rebuild (`instance_colours`), and
  `keep_instance_colours=true` keeps the colours written on them.

### Inspection

- Curvature and smoothness: script helpers `curvature`, `surface_grid` and
  `smoothness`, and `inspect_model(smoothness=...)`: per curved face its curvature range
  and ripples, per edge how its faces meet (corner, kink, tangent or smooth).
- Overhangs and undercuts in `inspect_model(printability=...)`: per body the
  down-facing areas that need support (`overhang_deg`, 45 by default) in spots with
  their place and height, and whether the support stands on the plate or on the part; a
  face resting on another body needs none.
- `get_model_context` names the bodies with kernel faults (`kernel_faults`,
  `kernel_check`) and how to repair them.

### Import and export

- New expert tool [`import_file`](docs/tools.md#import_file): a STEP, IGES or Parasolid file opens as a new part with
  3D Interconnect and the import diagnostics of SOLIDWORKS off for the call (options
  restored); the answer lists bodies, volumes, kernel faults and the repair. Meshes are
  refused with a pointer to `probe_reference` and `compare_mesh`.
- `export_model(max_bodies=...)` delivers a part of more than 64 bodies (up to 1000)
  with every body checked; its refusals name the exact next call.

### Sessions and answers

- `restart_solidworks(force=true)` also ends a call held by an idle SOLIDWORKS (a script
  waiting without CPU time) or by an unanswered dialog, and opens the documents again
  afterwards, since every CAD call now notes the open documents first; `RUNNING`
  answers suggest it in both cases. Verified live on SOLIDWORKS 2026 SP2.1.
- A request whose start the session journal could not record answers `NOT_EXECUTED`
  and can be repeated at once, and a finished operation keeps its outcome when the
  journal cannot record its end; neither quarantines the session.
- A part held by an open assembly is reverted, or restored after a failed edit, in
  place without a quarantine; the memory guard no longer restarts SOLIDWORKS while an
  assembly program builds its parts.
- After a small change of a large part only the changed bodies have their exact
  extents measured again (a large car body model: 10.7 s instead of 49.2 s); an edit or
  revert by `document_path` gives the previously active document back
  (`active_restored`).

### Fixes

- Body names: `extrude_checked(name=...)` gives the new body that name as its own, so a
  later cut no longer renames it; `rename_body` with the name a body already has pins
  it; the checked helpers report a name SOLIDWORKS refused (`body_rename`).
- The insertion check of `inspect_model` counts contact within the tessellation
  tolerance, so an insert resting on a curved floor no longer reads as partly blocked; a
  part edited by `parameters` is drafted with the values it was built with.
- The assembly snapshot after a script reads the name of each top-level component
  once instead of twice.
- `trim_surface` picks the piece in the standard view nearest to the normal of the
  sheet, so a sheet seen edge-on in the current view is trimmed too; `edges(near=)`
  measures a curved edge along the edge instead of at its chord.
- Cached exact extents follow the content of a part, not only its update stamp, which
  repeats after a revert; the refusal of `expected_revision="current"` by `export_model`
  recommends `get_model_context(detail="revision")`.

## 6.45.0rc1–rc13: script build helpers, surface edits and reliable sessions

- Parts without a shape program (`document_editable: false`): the server instructions,
  `model_api_lookup("python")`, the tool descriptions and the bundled skill now explain
  the `execute_python` path (script files, arguments, checkpoints), the failure answers
  of every helper and the raw calls that work on SOLIDWORKS 2026 where no helper exists.
  An unknown expert tool answers the nearest names; `CAD_SESSION_BUSY` names the
  operation in the way, its stage and how long it has shown no progress.
- Build helpers for scripts (`model_api_lookup("python_build")`): `feature`,
  `last_feature`, `rename_feature`, `bodies`, `volume`, `bbox`, `faults`,
  `snapshot()`/`diff()`, `copy_body`, `move_body`, `delete_bodies`, `suppress` and
  `rollback_to`; `plane`, `curve` and `outline` through the shape compiler's own code;
  `skin`, `loft_surface`, `offset_surface`, `knit`, `thicken`, `cut_with_surface` and
  `delete_face`. Creating helpers refuse a name in use (`NAME_TAKEN`).
- `extrude_checked` takes `end={"type": "up_to_face", "sheet": name}` to end at a sheet
  body and, when no variant builds, answers a `diagnosis`: the ray coverage of the
  target, its kernel faults and a blind extrusion to the measured depth. `edges(...)`
  returns stable `edge_id`s, `fillet` and `chamfer` refuse with the largest
  `buildable_size_mm`, `combine` takes `union`, `difference` and `intersection`, helpers
  give a body back the name SOLIDWORKS took from it (`name_kept`), and a dict, list or
  number left in `result` comes back as `data.result_json`.
- Surface edits for scripts: `trim_surface` (one tool, keep or remove the piece at a
  point), `extend_surface`, `fill_surface` (contact or tangent edges, `merge`, `solid`),
  `replace_face` and `move_face` (offset, translation or rotation). Each answers
  `{ok, feature, sheets, bodies, measured, part_changed}` with sheet areas and solid
  volumes before and after, keeps body names and deletes a result that fails its check
  (`WRONG_PIECE`, `NO_FEATURE`, `NOT_SOLID`, `BODY_PAST_SHEET`). Verified live on
  SOLIDWORKS 2026 SP2.1 against areas and volumes worked out by hand.
- Sheet bodies count as sheets: `delete_face` and the surface helpers measure a sheet by
  its area (an opened box used to report a bogus volume), and the `changes` of a script
  list `sheets_added`, `sheets_removed`, `sheets_renamed` and `sheets_changed`, plus
  `became_sheet` and `became_solid` for a body that changed kind instead of a removal
  and an addition. The `bodies_*` keys still mean solid bodies.
- A failed script reports what it changed (`changes`, `feature_health`, `post_state`)
  while SOLIDWORKS still answers. Health reports carry `new_errors`, `new_warnings` and
  `new_count`, `healthy` is now false while a warning is new, and `save_document` of
  such a part answers `SAVED_WITH_NEW_PROBLEMS` without refusing. An unexpected
  exception answers `INTERNAL_ERROR` with its type and the log file (it was
  `COM_MEMBER_MISMATCH`), an unknown legacy failure `TOOL_FAILED`.
- Kernel faults: the bodies a script added, changed or renamed are checked
  (`changes.kernel_faults`), `feature_health(bodies=true)` checks every solid body and
  `body_faults(body)` lists the faults. A faulty body no longer makes `combine` answer
  `NOT_JOINABLE`: the precheck answers `PRECHECK_UNAVAILABLE` and the native Combine
  runs under a guard (`GUARD_FAILED`); `COMBINE_FAILED` carries the kernel errors and
  coplanar faces, with the advice to inset the tool by 0.03 mm.
- Less waiting: kept colour rules repaint only the bodies a change touched
  (`colour_rules="changed"`, the new default of `execute_python` and `delete_features`;
  `all` repaints every face, `defer` waits for `save_document`), `post=[]` skips the
  tree, health and colour work a reading script does not need, and a second checkpoint
  of an unchanged unsaved part reuses the first instead of a 30-90 s copy. RUNNING
  answers name their stage, `timings_ms` breaks a call down, and a script that reports
  `progress(done, total)` gets `eta_sec` and `suggested_wait_calls`.
- Revisions: `observe_model`, `inspect_model`, `probe_model`, `compare_mesh` and
  `section_reference` accept `expected_revision: "current"`; `STALE_REVISION` carries
  `current_revision` and a recommended retry with it;
  `get_model_context(detail="revision")` skips the exact extents of every body;
  `execute_python(post=[..., "revision"])` adds `data.revision`.
- Script answers: the output once in `data.stdout` (above 8 KB clipped, whole in
  `data.stdout_path`), failures headed by `PYTHON_EXECUTION_ERROR`, `data.document` in
  every answer; `execute_python(document_path=...)` activates that part, opening it
  silently, or refuses with `DOCUMENT_MISMATCH`. The list of registered helpers survives
  a server restart (for up to a day), `helpers=[paths]` loads helper files for one call,
  and the unused `save_path`, `allow_unsaved_document` and `budget` arguments are gone.
- Silent opening: `open_document` and every opening inside the server take
  `external_references`: `skip` (the default, no dialog), `load` or `ask`, and answer
  `open_warnings`; a part with an external reference opened in 1.25 s without a dialog.
  New expert tools `list_external_references` and `break_external_references` (a
  checkpoint first, then proof that no body changed, or `BREAK_CHANGED_GEOMETRY` and a
  restore).
- Hangs: a RUNNING answer names a dialog that holds the call and whether the SOLIDWORKS
  window answers (`stuck_suspected` when it does not answer and nothing has moved for
  5 minutes). `restart_solidworks(force=true)` runs outside the call queue, checks the
  signs of a hang (`NOT_STUCK` otherwise), ends the process, answers the hung call
  `SOLIDWORKS_TERMINATED`, reopens the saved documents and names the newest checkpoint
  of each part; it has not yet been exercised on a real hang.
- Shared SOLIDWORKS: new expert tool [`session_lease`](docs/tools.md#session_lease) (`acquire`, `renew`, `release`,
  `status`); while another holder has it, `restart_solidworks` refuses with
  `SESSION_LEASED` and the automatic restart before a build is skipped (other calls are
  not refused). The memory state counts open documents (about 0.6 GB each is not
  growth), the automatic restart is also skipped while several documents are open, and
  new expert tool `server_memory` reports the MCP server process itself.
- Checks for any part: `inspect_model(interference=...)` checks every pair of bodies
  against `min_clearance_mm`, skipping pairs whose boxes lie farther apart, and answers
  `overlaps`, `too_close` and `passed`; `inspect_model(insertion=...)` tells whether a
  body goes into its host along a given direction (`blocked_share`, `blocked_at`,
  `passes`); script helpers `interference`, `distance` and `angle`.
- Many-body parts: `inspect_model` no longer refuses parts of more than 64 bodies
  (whole-part checks take up to 1000 visible bodies; `export_model` keeps 64 per
  delivery), and `ray_cast` and `height_map` send each tile of 64 rays only to the
  bodies whose box covers it (10 000 rays against 401 bodies: 5.2 s instead of 353 s).
- Smaller changes: `expert_tools` gives every tool a category, shows whole first
  sentences and answers `not_an_expert_tool` with the helper, constructor or main tool
  to use for words such as `loft` or `knit`; `observe_model(views=[], cameras=...)`
  renders the cameras alone; answers with images report `image_bytes`;
  `compare_reference` takes `reference_mesh`; `probe_model(mode="sections")` takes a
  `box` window; `ray_cast(faces=True)` reports `edge` and `vertex` hits.

## 6.44.0rc1–rc8: faster scripts and tree reads, display modes, curved height-map bases

- Shape programs: `sin`, `cos` and `sqrt` of plain numbers are plain floats, as `tan`,
  `hypot`, `radians` and `degrees` already were, so helper functions can compare them
  and take `abs()`; with a parameter inside they still give expressions that follow into
  native equations, and a negative `sqrt` argument names its program line. Parts saved
  before take the new form in an edit without rebuilding anything.
- Hidden bodies stay out of comparisons: `compare_mesh`, `section_reference`,
  `probe_model` sections, `probe_reference` renders,
  `compare_reference(source="native")`, the coloured views of `observe_model` and
  `inside_outline` colour rules take the visible bodies (a body named in `bodies` counts
  even when hidden) and list the rest in `hidden_bodies_left_out`; a part whose bodies
  are all hidden answers `MESH_EMPTY`.
- `normal_dir` colour rules judge a face by the share of its area that faces the
  direction (new `normal_min_share`, default 0.5), not by its largest display facet, so
  a cylinder side no longer counts as facing +Z; each rule lists `partly_facing`, the
  faces a lower share would take. Kept rules use the share from now on.
- `restart_solidworks(save_unsaved=true)` saves every unsaved document that has a file
  before restarting (`saved_before_restart`) and reopens it with its changes; a document
  that does not save stops the restart with `SAVE_BEFORE_RESTART_FAILED` and nothing is
  closed. `UNSAVED_DOCUMENTS` now recommends it; the automatic restart before a build
  still never saves documents.
- The server reads the feature tree in one fast walk inside a command scope (the
  inventory of every build, delivery checks, `delete_features`, `feature_health`,
  `list_features`): on an 819-feature part `list_features` takes 1 s instead of 34 s and
  the feature errors of the delivery check 1.3 s instead of 5.8 s. An absorbed sketch is
  reported once, not twice.
- `execute_python` scripts run inside one `CommandInProgress` scope, where a COM call on
  a large part costs about 0.3 ms instead of 4 ms: a script walking 819 features takes
  1.1 s instead of 19 s, and the SOLIDWORKS window keeps answering.
  `command_in_progress=false` runs a script outside the scope as before.
- `observe_model(display=...)`: `current` (the default), `shaded` or `shaded_edges`; the
  display mode of the view is restored afterwards (`VIEW_STATE_UNAVAILABLE` when the
  view does not take the mode) and the answer names the mode the frames show. A camera
  takes its own `width` (256-2000) with a matching `mapping`, and the compact answer
  lists `size_px`.
- Height maps over curved faces: `base="quadratic"` for `probe_model` and
  `probe_reference` height maps fits a quadratic surface instead of a plane and answers
  `base_surface` with its tilt and principal radii; every region that reaches the edge
  of the box says `at_box_edge` (`at_zone_edge`). A 3 mm niche on a cylinder of radius
  20 reads 3.01 mm deep instead of 0.60 mm. Verified live on SOLIDWORKS 2026 SP2.1.

## 6.43.0rc1–rc4: views of any part, kept colour rules and multi-part references

- `observe_model(bodies=[...])` works on any part, no shape program needed (up to 256
  visible bodies); cameras with `box_mm` or `fit` (`"all"` or body names) get their own
  scale, and every frame carries a `mapping` from model millimetres to pixels, also
  after a `fit="content"` crop. Verified live on SOLIDWORKS 2026 SP2.1 to within a
  pixel.
- Views arrive as thumbnails by default: `return_images` is `thumbnails` (at most
  256 px, the image files named in `images[].path`), `inline` (full size, the former
  behaviour) or `paths` (no image); `SOLIDWORKS_MCP_RETURN_IMAGES` sets the default, and
  `wait_operation` delivers views as the original call asked.
- `get_model_context(document_path=...)` describes that part, and the read-only tools
  (`observe_model`, `inspect_model`, the comparisons, the probes, `export_model`) make
  the document that was active before active again (`active_restored`); changing tools
  keep the changed part active.
- Kept colour rules: `set_face_colors(keep=true)` stores the rules in the part, and
  scripts that change the tree, `delete_features`, shape edits and `apply_colour_rules`
  paint new faces by them; new selectors `normal_dir` (with `normal_tolerance_deg`) and
  `inside_outline` (`plane`, `polygon`, `direction`), plus `list_colour_rules` and
  `clear_colour_rules(labels)`. The rules survive save, close and open.
- `probe_reference(meshes=[{path, label, transform}])` takes several meshes as one
  reference in every mode; the new mode `outermost_part_map` gives the label of the
  outermost part in every cell, areas and the boundary lines between labels, and
  `height_map` takes a `frame` with `box` as in `probe_model`.
  `section_reference(zone=[[min], [max]])` cuts both sections to a box and frames the
  overlay on it (`SECTION_EMPTY` when nothing is left).
- `restart_solidworks` reopens the documents that had a file, silently and in their
  order, makes the active one active again and lists their revisions (`reopen=false`
  leaves SOLIDWORKS empty); `execute_python` answers carry `memory`.
- Script helpers: `feature_index()` reads names, types, positions and ids of the
  top-level features in one pass (819 features in 0.8 s, a repeat call 47 ms), and
  `with insert_at(before=name) as made:` rolls back before a feature, runs the block,
  rolls forward even after an error and names the new features.
- Clients that drop undeclared arguments and fill in every declared default: a
  mode-specific argument at its declared default no longer counts as given (through such
  a client `probe_model` refused every mode but `diff_reference`), `section_reference`
  accepts a plane `{origin, normal}` with the filled-in `offset_mm`, and
  `get_executor_status` reports the behaviour in `client.transport.arguments`; the
  server instructions tell such clients to use the schema's names.
- A car-body-style acceptance program built from one shape program (78 lines, 33
  components: a body skinned through five curves, mirrored and capped, a recess, an
  inlaid pane in a raised frame, a groove and a coloured band) builds in 19 s with every
  face painted and drafts within 0.013 mm of the native bodies; an edit of one curve
  point rebuilds 16 of the 33 components, and the export is a coloured STEP of three
  solids. Verified live on SOLIDWORKS 2026 SP2.1.
- Fixes: the boundary lengths of `outermost_part_map` follow a simplified line instead
  of the cell staircase (a circle of radius 5 read 42 mm instead of 31.4 mm);
  `get_model_context(components=[...])` leaves out the persistent end-face ids of
  extrude records (about 700 characters each; `detail="full"` keeps them); the reference
  of `model.plane` says that with `points=` plane coordinates start at the first point
  and run toward the second.

## 6.42.0rc1–rc2: measuring the built part, smooth lofts in the draft

- New read-only tool [`probe_model`](docs/tools.md#probe_model)`(mode, document_path, ...)` measures the built part
  with native rays (up to 1000 per call); `source='draft'` probes the draft of its shape
  program, or of `code`, without SOLIDWORKS.
- `rays` answers point, distance, normal, body and the shape-program component whose
  feature made the face (`hits="all"` for every hit); `height_map` casts a grid of rays
  in a frame of your own (up to 250 000 nodes) and answers depth statistics, a robust
  base plane and `RECESS`/`BUMP` regions with area, extent, centre and depth, plus an
  npz file and an image; `sections` gives per-body polylines in a plane, outer loops and
  holes with length and area.
- `diff_reference` compares the same grid on the model and on a `reference_mesh`
  (optional `transform`): mean, rms, 95th percentile and the maximum with its place,
  regions `MODEL_ABOVE`/`MODEL_BELOW` beyond `tolerance_mm` and
  `MODEL_ONLY`/`REFERENCE_ONLY`, and a difference image.
- `diff_reference` also measures along the model face normal (`normal_mm`,
  `max_normal_mm`) and takes the tolerance, the regions and the image from it, so faces
  steep to the ray direction no longer produce sliver regions; `steep_nodes` counts the
  grid nodes on faces steeper than 75°.
- The draft of a smooth `sectioned_solid` with three or more sections follows the native
  loft (a natural cubic through the sections, sampled within 0.002 mm) instead of a
  ruled surface that was off by up to 3 mm: details placed on a loft are predicted
  within 0.011 mm of the native extents. Two-section and `spans='linear'` lofts are
  unchanged.
- Wrong argument sets are refused before any ray (`INVALID_ARGUMENT`; `STALE_REVISION`
  for an old revision), and `zone` or `direction`, the names `probe_reference` uses,
  answer `did_you_mean` with `box` or `frame`. Verified live: the height map of a box
  found its 3 mm pocket and 2 mm pad exactly, and the difference to the part's own STL
  export was 0.0000 mm.

## 6.41.0rc1: recipes for recesses, inlays, raised strips, facets and grooves

- Five shape-program recipes turn details that took many features by hand into one line
  each. `recess`, `inlay`, `raised_strip` and `facet` expand into planes, outlines and
  extrudes named after the recipe (ordinary components, counted toward the 512-component
  limit), so an edit rebuilds only what changed; `groove` is a node of its own.
- `recess(name, host, outline, *, depth, draft=0, floor='plane', direction=None)`:
  `floor='plane'` sinks the outline `depth` mm into the host and cuts outward with
  drafted walls; `floor='offset'` cuts to an offset of the face inside the outline, with
  straight walls.
- `inlay(name, host, outline, *, inset=0.3, thickness=0.8, proud=None, direction=None)`
  returns the host and the inlay: a pocket cut to an offset of the face and a separate
  body that fills it from the same outline, so the two touch at the walls; its top sits
  `inset` under the face, or `proud` mm above it.
- `raised_strip(name, host, outline, height, *, direction=None)` adds a strip body of
  constant height on the host face without consuming the host;
  `facet(name, host, outline, *, direction=None)` cuts the host flat through all,
  outward from the outline plane.
- `groove(name, host, points, *, width=0.3, depth=None, direction=None, max_piece_mm=15)`
  projects a spline onto the host, splits it at turns over 30° and into pieces of at
  most `max_piece_mm`, and sweep-cuts a circular profile along each piece; a piece
  SOLIDWORKS refuses is retried along the reversed path before `GROOVE_NATIVE_FAILED`
  names it. The draft leaves the host as it is (`estimated`).
- `direction` runs from the outline into the host (by default against the normal of the
  outline plane), and `model.face(host, direction=...)` without `origin` starts its ray
  inside the profile of the extrude that ends there, so recipe faces follow their
  outlines.
- Analyze warns `RECIPE_FLOOR_OUTSIDE` (a flat recess floor outside the host),
  `RECIPE_NO_EFFECT` and `RECIPE_REMOVES_MOST` (a facet taking more than half of its
  host); the draft of an `offset_from_face` end now follows the face instead of ending
  flat at the farthest ray.
- Verified live on SOLIDWORKS 2026 SP2.1 with native rays: the recess floor 3.000 mm
  deep with walls at 20.00°, the inlay 0.800 mm thick on its pocket floor, the groove
  0.149-0.150 mm deep along 156° including the joints; a patch of the recess depth
  rebuilt its floor plane, outline and cut and kept 12 other components.

## 6.40.0rc1: zones of faces and trimmed sheets

- New constructor `model.split_region(name, host, outline, *, direction=None)` projects
  an outline onto the faces of a one-body solid as a split line; it is a helper with no
  body. `model.appearance(region, rgb)` colours the faces inside the zone after every
  build. The zone is found from the geometry at every build (faces whose interior point
  lies inside the outline along the direction and is the first point of the body met
  there), so the colour follows edits that rebuild the faces and a Boolean that consumes
  the host. The host keeps its body, name and colour rules and stays usable.
- New `model.trim_sheet(name, sheet, outline, *, keep, direction=None)` splits a sheet
  the same way and keeps the pieces on the side of the point `keep`: a point outside the
  outline cuts a window, a point inside keeps the disc. The draft trims the drafted
  sheet exactly along the outline.
- Checks: `SPLIT_OUTSIDE_FACES` and `SPLIT_DIRECTION_AMBIGUOUS` (analyze predicts both
  from the draft solid and names the program line), `REGION_EMPTY`, `TRIM_REMOVES_ALL`,
  `TRIM_REMOVES_NOTHING` and `SPLIT_BODY_SCOPE`. An edit that moves an outline off its
  host fails with `SPLIT_OUTSIDE_FACES` and leaves the file byte for byte as it was.
- In-place parameter edits no longer refuse a part whose sheets lost faces to a split
  line or Delete Face ("Edited feature has no faces"). The interior point of a curved
  face is moved onto the true surface: taken from the tessellation it lay 0.019 mm
  inside, and the first-hit test missed the face.
- `get_model_context`: the compact answer names the surface bodies (`surface_bodies`),
  compact component records keep `sheets`, and a region lists `outline_loops` instead of
  its polygons (`detail="full"` keeps them). An offset surface of 0 mm is exact in the
  draft.
- Verified live on SOLIDWORKS 2026 SP2.1: zones on a box top that a union then takes, on
  a label in front of a cylinder, on the side of a smooth loft that is cut through and
  mirrored (the mirror carries the zone colour) and a ring zone with a hole. Only the
  zone faces change colour, a height edit moves the zone with its face, and
  `export_model(appearance=true)` carries the zone colours into the STEP.

## 6.39.0rc1: surfaces in shape programs

- Shape programs build sheets (surface bodies), listed in `draft.sheets` and never in
  `draft.bodies`. New constructors `boundary_surface(name, dir1, dir2=())`,
  `loft_surface(name, curves, *, guides=())`,
  `planar_surface(name, boundary, *, at=None)` (inside an outline, or a cap on the open
  edge loop of a sheet nearest `at`) and
  `offset_surface(name, source, distance, *, toward=None)`. `model.mirror` mirrors
  sheets too (not together with solids); combine, pattern and place stay solid-only.
- `knit(name, sheets, *, solid=True, tolerance_mm=0.05)` joins sheets into a closed
  solid (or one sheet), `thicken(name, sheet, thickness, *, toward=None, both=False)`
  makes a solid of a sheet, and `cut_with_surface(name, target, sheet, *, keep)` cuts a
  solid with a sheet that stays for further cuts. Sides are points: `toward` and `keep`
  name a point on the wanted side, which is checked with a ray after the build, and the
  other side is tried once (`SURFACE_SIDE_UNRESOLVED`). A half skin, its mirror and two
  planar caps knit into one closed solid.
- A boundary and a loft surface through the same curves are the same surface to
  0.0001 mm, and the draft builds the skin the way SOLIDWORKS does: a natural cubic
  through matching points between the curves. There is no tangency argument; the curve
  tangency settings changed nothing natively in four variants.
- Checks before a build: `SURFACE_CURVE_REVERSED`, `BOUNDARY_ENDS_OFF_CURVE` (with the
  gap), `BOUNDARY_CURVES_APART` and `LOFT_GUIDE_APART`; warnings
  `BOUNDARY_DIR2_RIPPLE_RISK` (dir2 curves across more than two dir1 curves),
  `KNIT_T_JUNCTION` (where the knit would tear) and `PLANAR_SURFACE_NOT_PLANAR`; after
  the build `KNIT_NOT_CLOSED` with the open edges and `SURFACE_NATIVE_FAILED` with every
  attempt.
- Sheets left at the end of a create or edit are hidden once the part has a solid, like
  planes and curves: while a surface body is visible, SOLIDWORKS writes every body of a
  STEP as a shell-based surface model. `export_model` refuses a visible sheet
  (`VISIBLE_SURFACE_BODIES`), `hide_body` and `show_body` find surface bodies, and
  `get_model_context(detail="full")` lists them in `body_state.surface_bodies`.
- A boss `up_to_next` passes through a visible sheet and ends at the next solid, as the
  draft assumes. `model_api_lookup("cheatsheet")` lists the arguments of each
  constructor under its name and stays under 3.6 KB.
- Verified live on SOLIDWORKS 2026 SP2.1: 32 components (a pod cut by a flat sheet, a
  capsule from a half skin and its mirror, a tube thickened 0.8 mm inward, an arch that
  cuts a block and is offset 2 mm) built in 9.5 s, with native volumes within 0.3 % of
  the draft and the wall 0.800 mm thick along rays. An edit of one curve point rebuilt
  only that curve, the skin, its caps, the knit and the cut (7.1 s).

## 6.38.0rc1–rc3: planes, outlines, curves and extrudes in shape programs

- New constructors for work that needed raw `execute_python` before, each with a draft,
  checks and edits: `model.plane` (origin and normal, three points, or a least-squares
  fit with `fit_rms_mm`), `model.outline`, `model.curve`, `model.surface_curve` and
  `model.extrude`. `model.face(host, origin, direction)` names the face a ray hits
  first, cast again at every build (`FACE_MISS`, `FACE_AMBIGUOUS`, `HOST_CONSUMED`).
- Planes, outlines and curves are helpers: no body, never in `draft.bodies`, hidden in
  the part. Inputs are checked by kind: an outline where a body belongs, or a body where
  a plane belongs, is `INVALID_COMPONENT_TYPE`.
- `model.outline` takes lines, 3-point arcs, open or closed splines and circles in plane
  or model coordinates, with outer loops and holes; it is built without automatic
  relations and must give one sketch region per loop. Errors name the segment:
  `OUTLINE_OPEN` (with the gap), `OUTLINE_CROSSING`, `OUTLINE_NESTING` and
  `OUTLINE_OFF_PLANE`. The draft draws a spline as the cubic SOLIDWORKS draws.
- `model.surface_curve` samples its points about 2 mm apart and projects them onto the
  live host at every build, along `direction` or to the closest point;
  `CURVE_OFF_SURFACE` names the points that miss or jump more than `max_jump_mm`. A
  groove projected onto a cone stayed within 0.00013 mm of it.
- `model.extrude`: `operation` `new`, `cut` or `join` (cut and join act only on `scope`,
  a touching neighbour stays separate, the result body takes the extrude's name); ends
  blind, mid-plane, `through_all`, `up_to_next`, `up_to_body`, `up_to_face` and
  `offset_from_face` (a negative distance runs past the face, for a recess under it);
  draft outward or inward. After the build the change must lie on the asked side and
  end where planned (±0.02 mm); one other variant is tried, otherwise
  `EXTRUDE_DIRECTION_UNRESOLVED` with both attempts. `FACE_BEHIND_PROFILE` is reported
  before the build.
- Draft: blind, mid-plane and through-all ends are exact (a 25° drafted pocket matches
  its analytic volume to 1e-6); ends that stop at other geometry are estimated by rays
  against the draft solids and listed in `estimated`. An edit rebuilds the changed
  component and its dependents; a surface curve or an extrude ending at a body or face
  is also rebuilt when anything upstream of its host changes, even in place.
- `up_to_next` follows measured SOLIDWORKS rules: a boss ends at the first body ahead
  that covers the whole outline; a cut goes through that body, cutting the scope bodies
  on the way, and makes nothing when it is out of scope. Every solid before the extrude
  is its input: preview builds them, and rebuilding one rebuilds the extrude and
  everything after it. Component records carry `next_body` and `next_distance_mm`.
- New draft warning `EXTRUDE_END_UNCOVERED` predicts refusals from rays: a boss up to a
  body that covers only part of the outline (`rays_missing`), a boss up to next with no
  single body under the whole outline (`first_bodies`), a cut up to next whose covering
  body is out of scope. A refused cut names the body in the way, and the hint states the
  rule and the alternatives that work: a depth, `through_all`, `up_to_face` or a wider
  scope.
- Also: `extrude_checked` accepts `up_to_next`; the draft of an `up_to_next` extrude
  meshes only the bodies its outline can meet; a preserved body that no longer resolves
  after a reconciliation names its component; checkpoints made within one clock tick
  keep their order. Verified live on SOLIDWORKS 2026 SP2.1, including a 32-component
  program built in 21 s and edits that rebuilt only the dependents.

## 6.37.0rc1–rc3: script files, live output, COM helpers and checked extrudes

- `execute_python(script_path=..., args=...)` runs an absolute `.py` file (UTF-8, up to
  600 KB) under its own name, so the traceback and `details.script_location` give the
  file and line; `args` reach the script as `ARGS`. New errors `INVALID_PATH`,
  `SCRIPT_NOT_FOUND`, `SCRIPT_LIMIT` and `INVALID_ENCODING`;
  `SOLIDWORKS_MCP_SCRIPT_ROOTS` limits the folders scripts are read from
  (`PATH_OUTSIDE_ROOTS`).
- `namespace="session"` keeps global names from call to call while the same document
  stays active; the expert `reset_namespace` drops them. The expert
  `register_helpers(paths)` runs up to 16 helper files before every script, compiled
  again only when a file changes (`HELPER_NOT_FOUND`; `clear=true` empties the list).
- Output while a script runs: the last 30 lines of stdout and stderr reach the
  operation's progress at most every 2 s; a `RUNNING` answer shows the last 5 and
  `get_executor_status` all 30. `progress(done, total, label)` sets the counter; until a
  script calls it, printed lines count as progress for the stall warning.
- Helpers in the script namespace, in mm (`model_api_lookup("python")`): sketch geometry
  in model coordinates (`sketch_points_mm`, `spline_points_mm`, `sketch_to_model`,
  `model_to_sketch`, `as_sketch`), `feature_data`, `modify_definition`, `error_code`,
  `end_condition_refs`, `select` with the right call for each kind of entity, `cast` and
  `supports`, `combine` tried on temporary copies first (`NO_OVERLAP`, `NOT_JOINABLE`,
  `COMBINE_FAILED`), `rename_body`, and `ray_cast` and `height_map` on
  `RayIntersections` (10,000 rays in 4.3 s).
- Script helper `extrude_checked(...)` tries the variants of a boss or cut (direction,
  draft side, offset side; the one along `toward` first) and deletes each one SOLIDWORKS
  refuses (`NO_FEATURE`), builds with an error (`FEATURE_ERROR`), that changes nothing
  (`NO_CHANGE`) or that misses `expect` probes, volume or body count (`PROBE_MISMATCH`,
  `VOLUME_OUT_OF_RANGE`, `BODY_COUNT`). Ends: blind, through all, mid plane, up to body,
  up to face and offset from face; the answer lists every attempt and what it measured.
- A script that changes bodies or the feature count reports `changes` (bodies added,
  removed, renamed and changed, and the feature count). `probe_rays` on faces and bodies
  uses `RayIntersections` and returns `normal` and `face_id` per hit.
- `rename_body` follows the measured SOLIDWORKS rule: feature names block nothing, but a
  name that a body carries elsewhere in the feature history is refused, including the
  body's own earlier default name. It then goes through a temporary name (`via`) and
  puts the old name back if that fails too; `extrude_checked` keeps the names of scope
  bodies the same way.
- Dialogs: `recover_environment` closes a lone What's Wrong window without a policy, a
  shape create that closed one lists it under `closed_dialogs`, and an untitled
  notification parked outside every monitor no longer counts as a blocking dialog
  (`window_details` marks it `offscreen`) or fails a script that succeeded.
- `feature_health` with `rebuild` or `end_refs` reports that it left the part dirty
  (`document_dirty`, `dirtied_by`, `dirty_note`); `get_executor_status` carries the
  output lines once.

## 6.36.0rc1: feature tree health, deletion without a cascade, no blocking What's Wrong

- New expert [`delete_features`](docs/tools.md#delete_features) (`delete_feature` for one name) deletes exactly the named
  features and the sketches only they use. Their dependents are listed first and refuse
  the call with `DELETE_CASCADE_REFUSED`; the recommended actions offer the call that
  deletes them too and the one with `allow_cascade=true`, which leaves them broken.
  `dry_run=true` only reports.
- A checkpoint comes first: if SOLIDWORKS deletes anything else
  (`DELETE_UNEXPECTED_LOSS`) or keeps a named feature (`DELETE_FAILED`), the part is
  restored from it. The rollback bar waits before the first deleted feature so the tree
  rebuilds once; the answer has the tree health, the bodies removed and added and an
  undo call.
- Measured: a plain SOLIDWORKS deletion also removes every feature that uses the deleted
  feature's body (mirrors, combines, joins), even when it is not a child; this is how a
  scripted deletion lost six features in a long session. On a copy of that large
  production part (1,490 features) `delete_features` removed exactly the ten features
  and their four sketches in 86 s (224 s without the rollback bar) and kept all 49
  bodies.
- New expert [`feature_health`](docs/tools.md#feature_health) lists every feature with an error or a warning in one call
  (0.12 s on an 862-feature part), each error with its `swFeatureError_e` name; the
  dependents of a deleted feature show at once, before any rebuild. Options: `scope`
  (`{"after": name}` or `{"names": [...]}`), `rebuild=true`, `end_refs` (references of
  extrudes up to a body, surface or vertex; each read rolls the model back, so
  `end_refs_limit` caps them, 8 by default) and `sketch_relations`. `execute_python`
  adds a tree summary when the feature count changes.
- What's Wrong no longer stops calls: every CAD call turns "Show errors every rebuild"
  off for its duration through the journaled preferences (8 ms), and a What's Wrong
  window open anyway is closed by the next call when it is the only window in the way,
  listed under `closed_dialogs` with the feature errors. Other dialogs are still left to
  a person. `recover_environment(dialog_policy={"rebuild_error": "close"})` closes it on
  request; `SOLIDWORKS_MCP_REBUILD_DIALOGS=1` keeps the setting and the window.

## 6.35.0rc1: checkpoints, strict arguments, end-condition codes

- New expert tools [`create_checkpoint`](docs/tools.md#create_checkpoint)`(label, document_path)`,
  `list_checkpoints(document_path)` and
  `restore_checkpoint(checkpoint_id, discard_unsaved)`. A checkpoint copies the saved
  part, or makes a silent copy with its unsaved changes (`unsaved_changes_included`),
  and the document keeps its path and dirty flag; the last 10 per part are kept.
- A restore refuses a part with unsaved changes unless `discard_unsaved=true`, keeps the
  state it replaces as a checkpoint of its own (`replaced_state_checkpoint_id`), reopens
  the part and returns its revision; a failed restore puts that state back
  (`document_restored`).
- With `execute_python(..., checkpoint=true)` the script runs only once its checkpoint
  exists, and a failed script names
  `restore_checkpoint(checkpoint_id, discard_unsaved=true)` as its first recommended
  action. Live: a checkpoint in 53 ms for a saved part (260 ms for 21 MB) and 343 ms
  with unsaved changes, a restore in 1.3 s.
- Every tool checks its arguments against its schema, nested `expert_tools` arguments
  included: an unknown key answers `INVALID_ARGUMENT` with `unknown`, `allowed` and
  `did_you_mean` instead of being ignored (`save_document(path=...)` used to drop the
  path and save the active part in place). Common aliases are renamed and listed under
  `normalized`: `path` and `file_path` to `filepath` or `document_path`, `revision` to
  `expected_revision`, and `tool`/`args` to `name`/`arguments` in `expert_tools`.
- `dispatch_new_tool` answers `INVALID_ARGUMENT` (was `INVALID_ARGUMENTS`), and
  `inspect_model` `body_pairs` takes up to 32 pairs (was 8).
- Extrude end-condition codes come from the SOLIDWORKS type library. The old table was
  shifted by one from "through next" on: expert `advanced_extrude` and `advanced_cut`
  built "up to surface" as offset from surface, "offset from surface" as up to body and
  "through next" as up to vertex, and the legacy `cut_extrude` built "through all, both
  directions" as through next. Every hard-coded API constant is now tested against the
  type library, which also fixed `swMateWIDTH`; shape programs were not affected.

## 6.34.0rc1: STL meshes from SOLIDWORKS, journaled options, Kiro long waits

- STL meshes come from SOLIDWORKS itself: one silent SaveAs of the whole part to 3MF
  gives every visible body as its own mesh, and the server writes one STL per body
  instead of reading every facet over COM. This covers `export_model`,
  `inspect_model(precision="tessellation")`, the expert `export_bundle` and the native
  silhouette mesh; the old reader, its `stl_backend` switch and
  `SOLIDWORKS_MCP_TESSELLATION_READER` are removed.
- A whole `export_model` in a fresh server process took 29.7 s instead of 63.5 s for a
  29-body part and 47.2 s instead of 157 s for a 46-body part; a large car body model
  that the old reader refused after 381 s exports in 13.2 s. The check that the source
  part is unchanged now runs once after the 3MF instead of before every body: the
  per-body phase of the 29-body part fell from 3.7 s to 0.08 s. At the same nominal
  deviation the meshes have up to three times the facets, since the 10° angle limit
  applies.
- A 3MF mesh is matched to its body by box and volume. A body without a unique match is
  written from its faces (bodies are never selected: a selected body could lose faces),
  and a mesh that fails the strict checks is written again from the faces with finer and
  coarser chords. Answers carry `stl_batch` (3MF time, matched, unmatched and ambiguous
  bodies) and per file `stl_sec` and `retessellated`; the manifest adds `stl_attempts`,
  how each mesh was made and the options read back.
- Export options are set once per export and must read back as set
  (`STL_SETTINGS_NOT_APPLIED`). Their original values are journaled before the first
  change and put back only while the option still holds this server's value; a journal
  left by an exited server process is replayed on connect (`preference_recovery`). The
  coloured STEP and 3MF options use the same journal.
- `export_model` records the user's selection (objects and marks, up to 2000) and
  selects it again after its STEP, 3MF and STL steps, whatever the outcome; before, the
  STEP export cleared it for good.
- `CommandInProgress` is written only by the outermost command scope: SOLIDWORKS counts
  the writes, and nested scopes had left it counting 37 after two exports. On connect
  the server releases a count left by a killed client (`command_in_progress_released`
  in `preference_recovery`).
- A part opened under its path in another letter case no longer fails every inspection
  and export with `OBSERVATION_STATE_CHANGED`: paths compare case-insensitively.
- The Kiro MCP client (clientInfo `kiro`) is a default long-wait client: it allows 24 h
  per call and sends no progress token, so a build or export comes back in one call.
- Known limit: opening a part with external references waits for the SOLIDWORKS dialog
  "Open External Referenced documents"; `open_document` and every tool that opens a
  part block until a person answers it.

## 6.33.0rc1: turntable presentation for screen recording

- New expert tool [`present_model`](docs/tools.md#present_model) (category
  `presentation`) turns the open part or assembly in front of the camera so a screen
  recorder can capture it. Only the view changes; geometry, display mode and the file
  stay as they are.
- `prepare` frames the whole turn and shows the first frame; `start` holds, turns and
  holds again, reusing a prepared frame while camera, window and model are unchanged,
  so a running recording does not jump. `stop` answers without COM while the turn runs,
  as does Esc pressed in SOLIDWORKS; `restore` returns the view saved before the first
  presentation of the document.
- Framing projects the box corners of the visible bodies through the whole turn with
  `IModelView.Transform` and, in perspective, the eye point and view-plane distance,
  which reproduces the pixels SOLIDWORKS draws. The largest extent takes `fill` (0.9)
  of the visible graphics area, centred; the camera does not turn while framing.
- Camera `elevation_deg` (12) above the model and SOLIDWORKS perspective at three
  object sizes; planes, sketches and origins are hidden. The turn steps with
  `RotateAboutAxis`, a fraction of the cost of an `Orientation3` assignment per frame,
  on a beat of `delay_ms`: by default 0.5 degrees every 33 ms (30 frames per second),
  one turn in about 24 s. `pivot_mm` puts the axis through any point when parts stick
  out to one side of the main body.
- An expert call with an invalid argument names the argument instead of printing the
  whole schema.

## 6.32.0rc1: shape-aware mesh comparison, reference probing and colours

- `compare_mesh` reports what distances hide: `ORIENTATION` (a face turned against the
  reference, with its turn axis), `DETAIL_MISMATCH`, `SUBTOL_SYSTEMATIC` (a face
  uniformly 0.3-1 tolerance off) and `CREASE_SHIFT`/`CREASE_MISSING`/`CREASE_EXTRA`
  from sections along X, Y and Z, with profile rows; normal statistics, heat maps tinted
  below the tolerance, a `sections` station table and a compact answer with
  `details_path`.
- `accept=[{zone, max_mm, reason}]` keeps intended differences out of the maximum,
  clusters and findings and checks them on their own; `baseline="last"` reports the
  regions that improved or got worse since the previous run.
- New COM-free `probe_reference` measures the reference mesh itself: `render` (any
  camera, zone close-ups, the model beside it), `sections` (creases, slopes,
  crossings), `height_map` (recesses and bumps with extent and depth),
  `feature_lines`, `fit` (plane, sphere, cylinder, cone, torus), `components` and
  `symmetry`.
- Claude Code as the MCP client (`claude-code`) waits up to 600 s per call by default
  (maximum 1200 s) and receives progress notifications every 10 s; the Claude desktop
  app bridge keeps 45 s. `get_executor_status.client.transport` says which applies.
- Smaller answers: short `RUNNING` answers, `inspect_model` returns only the requested
  checks, compact edit and analyze answers, `model_api_lookup("cheatsheet")`.
- Schemas without `oneOf`/`anyOf`; arguments sent as JSON text are decoded and legacy
  shapes mapped before validation. `SOLIDWORKS_MCP_SCHEMA_PROFILE=portable` serves
  strict function-schema copies (automatic for Gemini clients);
  `SOLIDWORKS_MCP_INLINE_IMAGES=0` returns view files instead of images.
- Colours: `model.appearance` (re-applied after every create and edit, mirrored bodies
  follow), `set_face_colors` rules, `set_body_color(colors={...})` and
  `export_model(appearance=true)` (STEP AP214 with colours, 3MF with body names).
  `execute_python` writes `MaterialPropertyValues` as verified arrays and adds the
  helpers `set_rgb`, `faces`, `save_as_copy` and `swconst`.
- Draft warnings `UNION_DISCONNECTED_PREDICTED`, `FILLET_EXCEEDS_GEOMETRY` and
  `FILLET_ROOM_TIGHT`; `preview_hint` names bodies the draft only bounds;
  `inspect_model(precision="tessellation")` finds STL defects before export;
  `validation="fast"` for edits checks only the changed bodies.
- Fits: `body_pairs` with `fit_check` (coaxial pins and holes: radial clearance,
  coaxiality, end gaps), `zone` and `local_minima`; clearance slack 0.001 mm with
  `raw_mm`.
- SOLIDWORKS is restarted between builds above 10 GB of memory
  (`SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB`, `0` disables).
- Export tessellates a rejected body twice more before refusing it; bounded cleanup
  removes exact duplicate and zero-area facets when the result stays closed and
  manifold. A slot or circle whose sizes change is rebuilt instead of resized in place.
- Language: `model.copy`, `model.split`, bounded `while` loops, `sorted`, `reversed`,
  `any`, `all`, `set`, `isinstance`, `map`, `filter`, symbolic `tan`, `hypot`,
  `radians`, `degrees` and numeric `atan2`, `asin`, `acos`, `floor`, `ceil`, `exp`,
  `log`. Expert catalog categories and synonyms; `observe_model` `fit="content"`,
  `color_by="body"` and `highlight`.

## 6.31.0rc1: faster large parts and reference meshes

- COM reads of the delivery check, request receipts, edit preflight and read-back and
  the context read run in one command scope; outside it every call cost 0.1-0.4 s on a
  large part. The embedded program record is cached by its checksum and recipe
  planning memoises its symbolic emission.
- The delivery check is stored beside the part under revision, program hash and
  configuration. `export_model` reuses an `inspect_model(precision="delivery")` of the
  same revision; after an edit only bodies whose fingerprint changed are checked again
  (`preflight_cache`: hit, partial or miss).
- Edits: `observe: false` also skips the camera framing, validation covers the changed
  components and their dependents, and the answer lists `updated_components` and
  `changed_bodies` with face count, volume and extent deltas.
- The revision describes the content: program revision, parameters, feature count,
  configuration and a fingerprint of every solid. View, display and appearance changes
  keep it. An edit of a part with only unsaved display changes saves it first
  (`auto_saved`); a feature changed by hand blocks with one `STALE_REVISION`
  (`document_dirty`).
- Errors: the domain code is the top-level error; program errors carry `fix: "code"`,
  the component, program line (`call_line` inside a helper) and the place, such as the
  station values or the crossing segments of an outline. Python errors in a program
  answer `PROGRAM_EXCEPTION` or `PROGRAM_SYNTAX` with their line.
- Draft: primitives are closed meshes and every combine, mirror, pattern and placement
  is evaluated with manifold3d, so drafted extents match the native ones.
  `NEAR_COINCIDENT_CUT` names a cutter face that stops less than 0.3 mm short of a
  parallel body face.
- Reference meshes: new `compare_mesh` (deviation both ways, clusters
  `MODEL_OUTSIDE_REFERENCE`/`REFERENCE_NOT_COVERED` with the program components on and
  near their faces, heat maps, include and exclude zones, optional translation fit) and
  `section_reference`; `compare_reference` accepts a mesh as the reference.
- Printability: walls use the B-rep normals and skip samples next to face edges, so a
  sharp wedge is no longer reported as a thin wall; `accept` lists intended relief,
  `contact_tolerance_mm` and `near_resting_bodies` describe the build plate.
- Constructors: `revolve` accepts two stations at one height; `surface_panel` makes a
  panel, recess or outline on a cylinder or sphere in one component, built natively as
  one sweep along equation curves and edited in place.
- A call waits at most 45 s by default and then answers `RUNNING`; clients that keep
  calls open can be named in `SOLIDWORKS_MCP_LONG_WAIT_CLIENTS`. Progress notifications
  go out at least every 10 s; `get_model_context` answers from its last live answer
  while an operation runs.
- New dependencies: `manifold3d` (draft Booleans), `trimesh` and `rtree` (reference
  meshes).

## Post-candidate update: optional vectorization weights

- Move the verified DexiNed/TEED exports to
  [SolidworksMCP-models](https://github.com/czuryk/SolidworksMCP-models).
  The main checkout and source ZIP no longer need Git LFS or model downloads.
- Keep CAD modeling available without weights. Tracing reports
  `MODEL_WEIGHTS_MISSING` or `MODEL_WEIGHTS_INVALID` with filenames, paths and
  installation instructions. Missing-weight requests stop before CAD queueing.
- Add an offline installer with SHA-256 verification and an optional external
  model directory. Existing installations remain supported. Region tracing
  identifies its separate SAM 2.1 / ViTMatte cache requirements.
- Verify missing, partial, corrupt and LFS-pointer installations with regression
  tests and a fresh native MCP lifecycle. [Setup](docs/setup.md#optional-vectorization-models)
  and [testing](docs/validation.md#live-tests).

## Post-candidate fix: localized standard planes (issue #1)

- `create_sketch(Front/Top/Right)` resolves the first three top-level `RefPlane`
  features and selects the feature with `Select2(False, 0)`. Localized and renamed
  planes no longer depend on English display names. Discovery is shared with the
  shape compiler; the public arguments remain unchanged.
- Failed lookup/selection reports the requested plane, resolved name, method and
  original HRESULT when available, without opening a sketch or misclassifying a
  false selection result as `COM_MEMBER_MISMATCH`.
- Reproduced on SOLIDWORKS 2026 SP2.1; all six English/Polish-name native lifecycles
  passed. Added ten regression tests. Thanks to **piotrostapiuk-ship-it** for the
  confirmed cause and proposed fix.

## 6.30.0rc1: large programs, observable exports and durable results

- The interpreter component budget increases from 128 to **512**. Limit errors
  identify the rejected node and numerical budget; analyze returns component_count,
  max_components and remaining_components even in compact responses. Geometry hashes
  are unchanged. All 12 size/family fixture lifecycles have passed.
- RUNNING answers, executor status and MCP notifications include phase counters,
  timestamps, phase_percent, rate_per_sec and seconds_without_progress. Heartbeats
  do not imply work advanced. Expert get_session_metrics stays available while CAD
  is busy. Status includes the current/last tessellation call without using COM.
- Exports retain normals, mesh settings, cache behavior and strict validation.
  Reader telemetry reports per-method time/call/cache/conversion statistics;
  RPC errors keep the HRESULT, method, phase, progress and partial-file facts.
  The default reader remains `compat`; `SOLIDWORKS_MCP_TESSELLATION_READER=bound`
  is an experimental A/B option using the same typed methods. Its three fresh
  native exports passed strict acceptance, but did not establish a speed benefit.
  No universal fix for session degradation or the original RPC loss is claimed.
- A failed union may retry once in a computed order, only after confirming unchanged
  features and bodies and proving a connected union on temporary copies. AABB only
  prunes candidates. Difference and intersection retain their input order. The body
  map records input_order/resolved_order and connectivity evidence. No sequential
  extra Combine features, geometry moves or relaxed tolerances are introduced.
  State comparison tolerates machine-roundoff differences in native mass properties
  (64 ULP at the measurement scale), while identities, feature inventory and face
  counts remain exact. This does not change geometry or delivery tolerances.
- Completed operation results survive reconnect in the operation_results table of
  the existing request-receipts database. This is historical evidence only; receipt
  retry decisions and session quarantine retain their existing authority. Results
  are checksum protected and committed atomically. Images are managed copies with
  hashes. Ordinary history expires after seven days, 128 results or 128 MiB; each
  JSON result and its image set are limited to 16 MiB apiece. Expiry tombstones are
  capped at 1024. Unresolved operations and request receipts are never auto-evicted.
  Missing assets, expired/corrupt results and unknown IDs have distinct diagnostics.
  Persistence failures do not repeat CAD or change a known mutation outcome.

## 6.29.5: response isolation and operation diagnostics

- Invalid tool results return `RESULT_SERIALIZATION_ERROR` before reaching the
  MCP writer. Handler outcome and response preparation are traced separately;
  rendering never repeats a CAD operation or changes its receipt.
- Session metrics join starts and waits by operation ID. Completed mutation
  outcomes and durations are counted once; waits and status queries are
  separate from recovery. `errors_by_code` remains a per-call counter;
  `operation_errors_by_code` counts distinct operation outcomes.
- Boolean count mismatches report expected/actual counts and the operation.
  Invalid component sequences return `INVALID_SEEDS` with an example.
- Tool descriptions clarify draft limitations, Boolean count assertions,
  component sequences, literal expert search and intentional overlaps.

## 6.29.4: descriptions and deprecations match the behaviour

No change in behaviour; what a client reads about the tools is now what they do.

- **Deprecated**, because every long call answers `RUNNING` and is collected with
  `wait_operation`: `get_job_result` (alias; no longer in the main tool list,
  still dispatched and listed in the expert catalog), `execute_python_async`
  (use `execute_python`) and `list_jobs` (use `get_executor_status` or
  `get_session_report`). Seven tools are deprecated in all; each names its
  replacement and `expert_tools describe` gives the migration.
- **Main tools.** `model_api_lookup` names the `templates` topics;
  `execute_model_code` names the warnings to read, the restore after a failed
  edit and what `idempotency_key` does now (replay, repeat after revert, repeat
  of a failed create); `observe_model`, `inspect_model` and `export_model` say
  that a closed part is opened; `compare_reference` explains `tolerance_mm`;
  `get_executor_status` names the version, code-changed and memory fields.
- **Expert tools.** `execute_python` no longer points to the asynchronous
  entry; `restart_solidworks` is described as the way to release memory too;
  feature-level fillet, chamfer, pattern and mirror tools, `export_file`,
  `create_multibody_insert`, `create_revolved_body` and
  `compare_body_silhouette_to_image` point to the shape constructor, template
  or main tool that now covers the ordinary case.
- **Reference topics** (`model_api_lookup`): `draft` describes the exact plane
  cuts and the warnings; `lifecycle` the answer fields `rebuild_mode` and
  `request_receipt` and when a repeat runs again; `tube_path` the tangent rule
  and the bend limit; `execution` the receipt rules and the status fields.

## 6.29.3: a rebuild is proven, not trusted

A full run of the live acceptance suite on 6.29.2 failed one case of
seventeen, once: after `H` went from 150 to 75 the bodies kept their old size.
The part the edit had saved held `H = 75` in its equations and dimensions and
every equation curve at its old points; a plain `ForceRebuild3` on the reopened
file regenerated all of it. SOLIDWORKS had answered the forced rebuild with
success without re-evaluating the curves, and the edit had reported success:
a saved part whose geometry did not match its parameters. The case passes when
it is run again; the cause in SOLIDWORKS is not known.

After the forced rebuild of an edit the server now checks up to three
equation curves that the edit must have moved (first, middle and last of those
that depend on a rewritten parameter or were rewritten themselves) against the
live dimensions, about 0.6 s. A stale curve earns one more evaluation and
rebuild (`rebuild_mode: forced_twice`); if it is still stale the edit fails
with `NATIVE_REBUILD_STALE` and the saved part is restored.

## 6.29.2: one revision per saved part

Verifying 6.29.1 through the MCP client confirmed its fix and found a defect
that had been there since document-bound receipts: an edit addressed to a part
that was **not open** answered `STALE_REVISION`. The request layer opened the
part under its normalised lower-case path, SolidWorks then reported the
document under that spelling, and the revision hashes the reported path. The
same saved bytes had two revisions, one per spelling.

- The request layer opens a document under the spelling the caller used; the
  lower-case form stays an identity for keys and receipts only.
- The revision uses the spelling the file system stores (`true_case`), so it
  is the same however the document was opened. Parts opened under their real
  spelling keep the revision they had.

## 6.29.1: the same edit after a revert

Verifying 6.29.0 through the MCP client confirmed its four fixes and found one
more defect of the request receipts. An edit, a `mode="revert"` and the same
edit again answered `IDEMPOTENCY_STATE_CHANGED`: the request key is derived
from the document, its starting revision and the payload, all three were the
same, and the receipt of the first run no longer matched the document. A
completed request whose document is back at the exact saved state it started
from now runs again (`request_receipt.attempt`); so does a create whose saved
part was deleted. `IDEMPOTENCY_STATE_CHANGED` has a recommended action.

## 6.29.0: fixes from verifying 6.28.0 through the MCP client

Every 6.28.0 fix was exercised through the MCP client (lookups, analyze
warnings, create, failing and successful edits, revert, inspection, native
silhouette, colour queries, export). All of them hold. The run turned up four
more defects:

- **Tube paths were solved twice.** SOLIDWORKS 2026 marks a 3D-sketch equation
  spline over defined when the tangent at its end is parallel to its chord and
  the tangent at its start is not. An interpolated path meets that in its last
  segment and wherever a segment ends a straight run, so every `tube` and
  `variable_tube` through three or more points earned a warning, a reversal of
  the curve and a forced rebuild of the whole part: 2 to 5 s per tube end in a
  65-component model, and once the reversal itself failed with
  `NATIVE_PATH_FAILED`. New paths are planned from the end whose tangent lies
  along the chord (`orient_path_chord`, recipe `path_chord_v2`); saved parts
  keep the direction their native curves were solved in. The reversal stays as
  a fallback and its error now says which step failed.
- **Lofts along a centerline.** SOLIDWORKS resolves the pick point of a loft
  section in screen space. The stations of a `variable_tube` have two vertices
  that lie in front of each other in the Front view the build runs in, so the
  connector started at either one: some hoses failed to loft with the aligned
  pick points of 6.28.0, others without them. The camera is now turned to the
  direction that shows every pick point clear of all other section vertices
  and framed on the sections while they are selected; it is restored
  afterwards (`pick_view`).
- **A failed create could not be repeated.** The identical call answered
  `DOCUMENT_NOT_FOUND`: the request receipt asked for the state of a part that
  was never saved. A create that failed and left no file now runs again under
  the same request key (`request_receipt.attempt`). A replayed failed edit
  says so in its message: `Not executed again: ...`.
- **Causes of a failed rebuild.** `likely_causes` listed every program warning,
  so a failed fillet was blamed on a tube elsewhere in the part. Only warnings
  about the component that failed are causes; the rest stay in
  `details.program_warnings`. Edit failures carry `stage: native_edit`.

`NATIVE_PATH_FAILED` now has a recommended action (repeat once, then move a
point by 0.01 mm). A recipe id of another kind stored under the same component
name no longer leaks into `sectioned_solid`.

## 6.28.0: fixes from the end-to-end retest

A complete figure (65 components, nine bodies, eight glued joints) was built
through the MCP client from two reference views. What it exposed:

- **Twisted lofts.** A loft between an ellipse and an exact circle came out
  twisted by a quarter turn: an hourglass instead of a cone, in
  `sectioned_solid` with two sections and in `spans="linear"`. SolidWorks
  starts the connector of a circle at an arbitrary vertex; every section is now
  selected with a pick point at the same angular position
  (`ParametricCompiler.connector_points`). The same change removed the kernel
  faults of a three-section loft that ends in a circle.
- **A failed rebuild names its feature.** `NATIVE_REBUILD_FAILED` lists the
  failing features in tree order with their type and component, explains the
  first one and recommends the next call.
- **Tight tube bends are announced.** analyze, create and edit warn with
  `TUBE_BEND_TOO_TIGHT` when a path bends tighter than the tube radius: such a
  sweep can build and then fail when a parameter scales the model
  (`solidworks_mcp/shape_checks.py`).
- **Invalid bodies are reported at once.** create and edit warn with
  `NATIVE_BODY_INVALID` (body, fault count, owning components) instead of
  leaving it to `export_model`, whose refusal now names the components too.
- **`export_model` answer.** The compact answer carried text under `details`,
  which the server reads as the dictionary of a failed call: a successful
  export ended in an unhandled error after the files were written. Only the
  MCP path was affected.
- **Wall check.** A wall is counted where the far face is within 35 degrees of
  parallel; acute edges are reported separately and never fail. `thin_spots`
  lists up to three thin places with their thickness and area.
- **`compare_reference`.** A level passes when the model matches at a height
  within the tolerance of the level, so a horizontal edge that is slightly off
  no longer fails the level it crosses.
- **`measure_reference`.** A query may name a `color`: it then measures that
  coloured element inside the figure (eyes, teeth), ignoring hairlines.
- **Draft.** A plain box that covers one whole side of its target is a plane
  cut, an intersection is clipped to a box mask, an inward surface patch stays
  inside its host. The first two are exact.
- **Guidance.** New pitfalls (tube bends, wide surface-patch masks on curved
  hosts) and the template `curved_inlay`: an inlay that wraps round a cylinder
  with radial walls.

## 6.27.0: checks on the built bodies, patterns, templates

- **Native silhouette.** `compare_reference(document_path, source="native")`
  compares the tessellation of the bodies as built with the reference image, so
  cuts, surface patches and anchored features count. The default
  `source="draft"` stays COM-free (`solidworks_mcp/mesh_checks.py`,
  `automation/native_mesh.py`).
- **Printability.** `inspect_model(printability=true | {min_wall_mm, up})`
  reports whether the assembled model stands on its base (centre of mass over
  the footprint, margin, tip angle) and the thinnest wall of every body with
  its location. `passed=null` marks a thin spot smaller than 2x2 walls, usually
  a sharp edge.
- **Patterns.** `model.pattern(name, components, count=, step=(dx, dy, dz))`
  and `model.pattern(..., count=, axis="Y", center=...)` create one native body
  pattern instead of `count` placed components. A row costs one spacing
  dimension, a full circle none: the direction is a native line tied to the
  ends of an equation curve.
- **Templates.** `model_api_lookup("templates")` lists vetted programs for
  common printable parts (`pin_socket`, `inlay`, `hinge`, `collar`,
  `mirrored_limb`, `open_shell`); `model_api_lookup("template:<name>")` returns
  the code. Every template is built and its clearance measured by the live
  acceptance test (`solidworks_mcp/shape_templates.py`).
- **Speed.** `rounded_prism` and `prism` are swept planar 3D-sketch profiles:
  no depth dimension and no body move, so nothing enters the equation manager.
  On the 88-component reference an edit takes 25 s instead of 30 s (67 s in
  6.24.0). Parts saved with the extrusion recipe keep it.

## 6.26.0: draft first, build once

A native build of a 90-component model takes minutes and every edit a full
rebuild. This release adds the fast loop that precedes them.

- **Draft.** `execute_model_code(mode="analyze")` returns predicted extents of
  every resulting body in milliseconds; `draft_views` adds silhouette images.
  No SolidWorks call is made (`solidworks_mcp/shape_draft.py`).
- **Reference comparison.** `compare_reference(image_path, view, code |
  document_path)` compares the draft silhouette with a reference image: IoU,
  size deltas, a level-by-level table of left/right extents in mm with the
  worst deviations first, and an overlay image.
- **Revert.** `mode="revert"` restores the saved state before the last edit in
  seconds, up to three edits back (`.solidworks-mcp-history` beside the part).
- **Constructors.** `prism` (polygon outline), `rounded_prism` with radius 0
  (plain box), `revolve(closed=True)` (ring).
- **Self-contained guidance.** The server instructions carry the workflow;
  `model_api_lookup` has `workflow`, `draft`, `examples` and `did_you_mean`.
- **Speed.** Straight tubes are analytic cylinders with no equation-manager
  entries; dimension equations are added once at the end of a build; feature
  renames use the native name index; tree and graphics refresh are suspended
  during a build (`SOLIDWORKS_MCP_LIVE_BUILD=1` restores it). Measured cost: each
  equation in the SolidWorks equation manager adds about 0.28 s to every forced
  rebuild.
- **Operations.** `get_session_report` (expert) summarises the local call
  trace; `get_executor_status` reports whether the running process is older
  than the code on disk and how much memory SolidWorks holds; mutations warn
  with `SOLIDWORKS_MEMORY_HIGH`; the native undo list is released after every
  committed mutation. `export_model` and `observe_model` answers are compact;
  `execute_model_code(observe=[...])` selects the views returned after a
  mutation. Standard planes are found by position, not by their English names.

## 6.25.0: long operations, compact answers, new recipes

- **Long operations.** A tool call waits at most `SOLIDWORKS_MCP_SYNC_WAIT_SEC`
  (default 45 s, below the 60 s request limit of MCP clients). A longer
  operation keeps running and the call answers `status: RUNNING` with an
  `operation_id`; `wait_operation` returns the original result, images
  included. A finished operation never quarantines the session.
  `reconcile_session` is only for a really unknown outcome.
- **Recovery.** `get_executor_status` separates busy from orphaned work by the
  identity of the owning process. `restart_solidworks` (expert) performs the
  verified restart and refuses while unsaved documents are open. Mutations
  journal their checkpoint, source hash and starting revision.
- **Compact answers.** `get_model_context`, `reconcile_session`,
  `get_executor_status`, create/edit, analyze and `inspect_model` return what
  the next step needs; `verbose=true` or `detail="full"` restore the full form.
- **Patch edits.** `execute_model_code(mode="edit", patch=[{old, new}])` edits
  the embedded program in place; `analyze` with `document_path` previews the
  rebuild plan. Every mutation reports `timings_ms` by phase.
- **Recipes.** Slot (stadium) `rounded_prism`; `fillet` and `chamfer` with
  numbering-independent edge selectors; a two-point `tube` as an analytic
  cylinder; `axis` on `rounded_prism`, `revolve`, `dome`, `sectioned_solid`;
  `spans="linear"` for ruled lofts.
- **Tools.** Shape tools open or activate `document_path`; `observe_model`
  takes custom cameras and `flat=true`; `export_model` writes
  `stl/<BodyName>.stl` and supports `replace=true`; `measure_reference`
  checks sizes against `expected_mm`; errors carry executable
  `recommended_actions`; tooltips no longer count as modal dialogs.
- **Speed.** Unchanged native equations are no longer rewritten: a parameter
  edit of the 270-feature reference went from 67 s to about 33 s.

## Discovery and working view

- Shape constructor lookup uses actual signatures, including keyword-only arguments.
  Shared server instructions are short; detailed limits are fetched by topic.
- Four compatibility tools are marked `DEPRECATED` with concrete replacements:
  `extrude_sketch`, `cut_extrude`, `compare_sketch_to_image`,
  `create_semantic_primitive`. Schemas and dispatch remain available; discovery
  adds `solidworks-mcp/deprecation` metadata. Expert tools with unique capabilities
  remain active.
- Shape construction frames each completed component; create finishes on the
  whole model and edit frames changed live outputs. Camera orientation is
  preserved and pixel framing is checked. Camera failures are warnings and do
  not roll back valid solids. Perspective views need manual framing.
- Observation still restores the working camera. No extra screenshot or CAD
  helper is required for live framing; expert/raw edits can use `zoom_to`.
- Geometry recipes, saved-program ownership and strict delivery acceptance retain
  the 6.23 behavior. Restart the MCP client to load this release.

## Post-retest compatibility and export polish

- New `sectioned_solid` profiles share emitted radius coefficients at every
  rational-quarter seam. Saved v1/trigonometric recipes retain their original
  representation during edits; no document migration is required.
- Affine dimensional equations keep coefficients in model units. This avoids
  tiny factored multipliers and huge integer terms without rewriting the curve
  emitter or rounding geometry to different dimensions.
- `get_model_context(check_edit_compatibility=True)` optionally compares native
  feature names/types to ownership metadata. Fast context returns `NOT_CHECKED`
  and conditional editing; `document_editable` only means an embedded program
  exists. Native definition/rebuild guards still run at execution.
- `request_receipt.native_mutation_started` distinguishes shape-program
  preflight rejection from a mutation attempt. Unknown legacy operations report
  null. `callback_invoked` is explicit; legacy `cad_executed` retains callback-entry
  semantics. `source_preserved` compares clean native fingerprints, not just a
  successful callback. Replay describes a historical result and does not mutate.
- `export_model` remains strict by default (`mesh_cleanup="none"`). Optional
  `mesh_cleanup="bounded"` applies only after raw STL fails: seam displacement
  <= 0.00006 mm, at most 10 collapsed facets and 64 local winding corrections,
  with tighter count-relative limits. No hole filling or general remeshing.
  Multiple connected surfaces are refused for cleanup, so inner shells are not
  inverted. Valid raw hollow meshes bypass cleanup. The unchanged validator
  checks the written float32 STL against native bounds/volume. Raw rejected STL,
  hashes, facet indices and displacement audit remain separate diagnostic files
  inside successful deliveries; only `kind="stl"` entries are final meshes.
  `diagnostics_directory` optionally retains raw STL and bounded facet samples
  after rejection, in a separate new directory. Source SLDPRT remains identical.
