# Tool reference

Generated from SolidworksMCP **6.46.0rc68**: **140 tools**, **17 in the default profile**, **123 expert operations**, including **7 deprecated compatibility calls**.

[Project overview](../README.md) · [Companion skill](../skills/solidworks-mcp/SKILL.md) · [Complete JSON schemas](tool-schemas.json)

Descriptions, defaults and input constraints below come from the server code. Required means required by the JSON schema; descriptions can impose additional conditions, such as a saved document and a fresh revision for an edit. Nested structures, unions and complete validation rules are in `tool-schemas.json`, under `tools.<tool_name>.inputSchema`.

## Calling tools

Call a default-profile tool directly. For an expert operation, discover its name, read its schema, and pass its arguments through `expert_tools`:

```json
{"action": "list", "query": "color"}
{"action": "describe", "name": "set_body_color"}
```

Then call `expert_tools` with `action="call"`, `name` and an `arguments` object matching the described schema. Search is a case-insensitive literal substring, not a multi-keyword query. `SOLIDWORKS_MCP_TOOL_PROFILE=expert` exposes the full catalog directly. Existing direct names remain callable for compatibility.

A long call can return `RUNNING`. Collect it with `wait_operation`; do not submit the mutation again. `get_executor_status` is available while CAD is busy. Use `reconcile_session` only for an unknown, quarantined outcome.

## Default profile

| Tool | Purpose |
|---|---|
| [`get_model_context`](#get_model_context) | Start here: connect and read the active document, revision, parameters and bodies. Compact summary by default; components=[names] adds those component records, detail=full the whole map. include_source retrieves its editable program; check_edit_compatibility optionally checks unmanaged features. On a large multibody part a call after any change or save takes about a minute (exact extents of every body); a repeated call is fast. |
| [`model_api_lookup`](#model_api_lookup) | Look up shape constructor signatures, topics and examples; COM-free. Read 'cheatsheet' (3 KB) and 'pitfalls' first, then single topics; topic='all' returns the whole reference (about 165 KB). 'index' lists constructors and topics; a constructor ('sweep' or 'model.sweep') answers its text with an example that builds; also 'workflow', 'examples' (one snippet per constructor), 'templates' (vetted joints: peg and socket, inlay, hinge, collar), 'template:&lt;name&gt;' as code and 'python' (the helpers and traps of expert execute_python). An unknown topic answers did_you_mean. The limits topic gives numerical component, execution and draft budgets. |
| [`execute_model_code`](#execute_model_code) | Build or edit native solids from Python using the injected model. Analyze is COM-free: predicted extents of every body in milliseconds (draft_views adds silhouettes; component_count and remaining_components show the budget, topic limits), so check proportions before a native build that takes minutes; with document_path it previews the edit plan. Create saves a new part. Edit needs document_path and a fresh expected_revision plus patch (exact replacements, preferred), code or code_path, or only parameters; a failed edit restores the saved part. Revert undoes the last edit. Preview (components=[names]) builds only those components and their inputs in a temporary part: seconds instead of a full build. Create and edit return views. Read warnings in every answer (stable warning_id, new=true when the last revision lacked it; topic warnings): TUBE_BEND_TOO_TIGHT, SURFACE_PATCH_*, LOFT_STEEP_SECTIONS and COPLANAR_UNION_CONTACT predict a native failure; NATIVE_BODY_INVALID means export_model will refuse the body. |
| [`observe_model`](#observe_model) | Capture revision-bound native views at shared scale (default front, right, isometric; with cameras and no views, the cameras alone); restores the working camera afterward. components gives a close-up with context; cameras adds custom views; fit="content" crops empty margins; color_by="body" paints every body (of an assembly: every component, a section filled by component) its own colour; highlight=[components] tints them. For the user: hide, explode, opaque, section, labels and pose arrange an assembly in the pictures only, compare_with puts another model or an earlier state beside it. flat=true writes &lt;directory&gt;/&lt;view&gt;.png. sections adds targeted radial samples. return_images="inline" sends every frame at full size (hundreds of KB each): keep the default thumbnails and read the files you need. |
| [`measure_reference`](#measure_reference) | Measure visible image extents in explicit pixel ROIs; COM-free, no CAD entities. With calibration, expected_mm and tolerance_mm each query returns check {delta_mm, passed: true/false/null}: batch 5-10 landmarks per approved view before delivery. Mark occluded boundaries unknown. A query with color measures one coloured element inside the figure (eyes, teeth). Not needed to start the first volume; this is not semantic segmentation. |
| [`compare_reference`](#compare_reference) | Compare the model silhouette with a reference image in seconds. The silhouette is drafted COM-free from code (before any native build) or from the saved part at document_path; source="native" uses the bodies as built and is the check before delivery. Returns IoU, size deltas, a level table of left/right extents in mm (worst first) and an overlay image; one call per approved orthographic view. image_path may also be a reference mesh (.stl/.obj/.ply) rendered in the view (transform places it). A silhouette misses everything inside it: compare_mesh checks details in 3D. |
| [`inspect_model`](#inspect_model) | Measure native geometry without images. Only the requested checks come back; bodies=[names] (or no check) adds body facts. body_pairs checks fits (each passed=true/false/null): zone limits a pair to a box, fit_check measures coaxial pins and holes, local_minima lists every near-contact place. interference={} checks every pair at once (overlaps, gaps below min_clearance_mm). precision=delivery adds exact bounds and kernel/feature health; precision=tessellation checks the STL of every body as export_model writes it. printability={}: does the model stand on its base, the thinnest wall and the overhangs that need support. smoothness={}: curvature, ripples and kinks of faces. On an assembly: interference and body_pairs of components, motion={moving, axis, angles\|travel} turns or slides components without moving the model (margin, first contact), and checks="asm.check..." runs the checks of an assembly program without an edit: insertion, tool access, path, seating, passage of a wire, a mechanism driven by its mate. |
| [`export_model`](#export_model) | Publish checked SLDPRT, STEP, per-body STL (stl/&lt;BodyName&gt;.stl, stable across rebuilds), print files (print/stl in print orientation and, with Bambu Studio installed, a checked Bambu project with plates by colour; print=false turns them off) and manifest to a new directory from a saved clean part; replace=true republishes over its own earlier delivery. Preserves source; strict raw STL validation by default. Export success does not certify likeness, parameter cycling or print-process readiness. |
| [`compare_mesh`](#compare_mesh) | Compare the built bodies with a reference 3D mesh (STL/OBJ/PLY) both ways in model mm: mean/p95/max distance and clusters beyond tolerance_mm (MODEL_OUTSIDE_REFERENCE, REFERENCE_NOT_COVERED), plus what distances hide: ORIENTATION (turned face), DETAIL_MISMATCH, SUBTOL_SYSTEMATIC, CREASE_SHIFT/MISSING/EXTRA with section profile rows; each names body and components. An assembly (or a part with documents) is compared as one model: bodies are labelled &lt;component&gt;:&lt;body&gt;. accept keeps intended differences out of max and clusters; baseline="last" says what improved or got worse. Everything in details_path; heat maps tint below tolerance. 15-40 s. |
| [`section_reference`](#section_reference) | Cut the built bodies and a reference 3D mesh with one plane in model coordinates: segment counts, how far each section is from the other (mean, max and where) and an overlay image (blue reference, red model). |
| [`probe_reference`](#probe_reference) | Measure the reference mesh itself, COM-free. mode: render (shaded views and cameras, zone close-up; with document_path the model beside it), sections (per station creases with turn, straight runs with slope, crossings), height_map (zone and direction: heights, slopes, base plane, RECESS/BUMP with extent and depth, values at points), feature_lines (crease lines: length, turn, convex or valley), fit (plane/sphere/cylinder/cone/torus in a zone: parameters, rms, best), components, symmetry, nodes (the meshes of a GLB/glTF scene; pick one with meshes=[{path, node, label}]), planes (flat regions: normal, offset, area, outline), centerline (axis and radius of a tube in a zone), outline (frame Front/Top/Right or {origin, normal, x_dir}: projection, or section=true, as polygons for model.outline). Model mm after transform; fit_size_mm scales an unscaled reference. |
| [`probe_model`](#probe_model) | Measure the built part read-only in a frame of your own (source="draft": the drafted program, COM-free). mode: rays (hits, body, component); height_map (rays from origin + a*u + b*v along w: depths, base plane, RECESS/BUMP, values at points, npz, image); sections (polylines per body in a plane: outer loops, holes, areas); diff_reference (model and reference mesh height maps in one frame: difference stats, regions beyond tolerance_mm, image). |
| [`get_request_status`](#get_request_status) | COM-free durable receipt lookup by idempotency_key (request_receipt.key of a mutation answer). Historical evidence only; never executes or retries CAD. |
| [`wait_operation`](#wait_operation) | Collect a long operation: COM-free bounded wait by operation_id. While it runs returns a short status RUNNING (elapsed_sec, stage, progress); once it finishes returns exactly the result of the original tool, including views. Never cancels, repeats or alters the operation. Sends MCP progress notifications while it waits. |
| [`get_executor_status`](#get_executor_status) | COM-free executor status, safe while SolidWorks is busy: busy=true is running work (use wait_operation), quarantined=true an unknown outcome. Reports server.version, code_changed_since_start (true: reconnect to load new code), the client and its wait limit, and SolidWorks memory. With operation_id adds its status and result_summary. |
| [`reconcile_session`](#reconcile_session) | Only for an unknown outcome (quarantined session): inspect native state by the journal operation_id; not needed after a finished long operation. Never replays the command; an orphaned COM worker needs a verified SolidWorks restart. |
| [`expert_tools`](#expert_tools) | Discover expert operations: list with optional query (a word or a category: sketch, geometry, reference, view, export, appearance, session, document, raw_api, measure, presentation, checkpoint, features), describe one schema (brief=true: argument names and types), then call with nested arguments. Covers colours (set_face_colors, set_body_color), export_file, open/close_document, restart_solidworks, get_session_report, a turntable of the model for screen recording (present_model), checkpoints of a part (create_checkpoint, restore_checkpoint), the feature tree (feature_health: errors and broken references; delete_features: the named features only, dependents listed first; suppress_features, set_sketch_plane, group_features, reorder_feature, rollback_to), custom features and raw API (execute_python, checkpoint=true for a way back). DEPRECATED entries name replacements. execution_timeout_sec and return_images of the called tool go inside arguments. Read model_api_lookup("python") before execute_python. |

## Expert index

| Tool | Lifecycle |
|---|---|
| [`add_dimensions_batch`](#add_dimensions_batch) | Supported |
| [`advanced_cut`](#advanced_cut) | Supported |
| [`advanced_extrude`](#advanced_extrude) | Supported |
| [`analyze_sketch_dof`](#analyze_sketch_dof) | Supported |
| [`apply_colour_rules`](#apply_colour_rules) | Supported |
| [`bind_mesh`](#bind_mesh) | Supported |
| [`blueprint`](#blueprint) | Supported |
| [`body_volume`](#body_volume) | Supported |
| [`break_external_references`](#break_external_references) | Supported |
| [`cancel_operation`](#cancel_operation) | Supported |
| [`chamfer_edges`](#chamfer_edges) | Supported |
| [`check_clearance`](#check_clearance) | Supported |
| [`circular_pattern`](#circular_pattern) | Supported |
| [`clear_colour_rules`](#clear_colour_rules) | Supported |
| [`close_document`](#close_document) | Supported |
| [`close_sketch`](#close_sketch) | Supported |
| [`compare_body_silhouette_to_image`](#compare_body_silhouette_to_image) | Supported |
| [`compare_sketch_to_image`](#compare_sketch_to_image) | Deprecated; use `compare_sketch_to_reference` |
| [`compare_sketch_to_reference`](#compare_sketch_to_reference) | Supported |
| [`compare_sketches`](#compare_sketches) | Supported |
| [`connect_solidworks`](#connect_solidworks) | Supported |
| [`create_checkpoint`](#create_checkpoint) | Supported |
| [`create_multibody_insert`](#create_multibody_insert) | Supported |
| [`create_new_assembly`](#create_new_assembly) | Supported |
| [`create_new_part`](#create_new_part) | Supported |
| [`create_parametric_sketch`](#create_parametric_sketch) | Supported |
| [`create_revolved_body`](#create_revolved_body) | Supported |
| [`create_semantic_primitive`](#create_semantic_primitive) | Deprecated; use `create_revolved_body`, `create_swept_member`, `create_multibody_insert`, `shell`, `mirror_feature`, `linear_pattern`, `circular_pattern`, `create_parametric_sketch`, `execute_cad_plan` |
| [`create_sketch`](#create_sketch) | Supported |
| [`create_sketch_on_face`](#create_sketch_on_face) | Supported |
| [`create_swept_member`](#create_swept_member) | Supported |
| [`cut_extrude`](#cut_extrude) | Deprecated; use `advanced_cut` |
| [`delete_feature`](#delete_feature) | Supported |
| [`delete_features`](#delete_features) | Supported |
| [`draw_arc`](#draw_arc) | Supported |
| [`draw_circle`](#draw_circle) | Supported |
| [`draw_line`](#draw_line) | Supported |
| [`draw_polygon`](#draw_polygon) | Supported |
| [`draw_rectangle`](#draw_rectangle) | Supported |
| [`drive_mate`](#drive_mate) | Supported |
| [`execute_cad_plan`](#execute_cad_plan) | Supported |
| [`execute_python`](#execute_python) | Supported |
| [`execute_python_async`](#execute_python_async) | Deprecated; use `execute_python`, `wait_operation` |
| [`export_bundle`](#export_bundle) | Supported |
| [`export_file`](#export_file) | Supported |
| [`export_print_set`](#export_print_set) | Supported |
| [`export_sketch_geometry`](#export_sketch_geometry) | Supported |
| [`extrude_sketch`](#extrude_sketch) | Deprecated; use `advanced_extrude` |
| [`feature_health`](#feature_health) | Supported |
| [`fillet_edges`](#fillet_edges) | Supported |
| [`fix_freeze_bar`](#fix_freeze_bar) | Supported |
| [`get_capabilities`](#get_capabilities) | Supported |
| [`get_document_info`](#get_document_info) | Supported |
| [`get_environment_status`](#get_environment_status) | Supported |
| [`get_feature_status`](#get_feature_status) | Supported |
| [`get_job_result`](#get_job_result) | Deprecated; use `wait_operation` |
| [`get_session_metrics`](#get_session_metrics) | Supported |
| [`get_session_report`](#get_session_report) | Supported |
| [`get_sketch_status`](#get_sketch_status) | Supported |
| [`get_solidworks_info`](#get_solidworks_info) | Supported |
| [`group_features`](#group_features) | Supported |
| [`hide_body`](#hide_body) | Supported |
| [`history`](#history) | Supported |
| [`identify_print`](#identify_print) | Supported |
| [`image_to_sketch`](#image_to_sketch) | Supported |
| [`import_file`](#import_file) | Supported |
| [`linear_pattern`](#linear_pattern) | Supported |
| [`list_bodies`](#list_bodies) | Supported |
| [`list_checkpoints`](#list_checkpoints) | Supported |
| [`list_colour_rules`](#list_colour_rules) | Supported |
| [`list_external_references`](#list_external_references) | Supported |
| [`list_features`](#list_features) | Supported |
| [`list_jobs`](#list_jobs) | Deprecated; use `get_executor_status`, `get_session_report` |
| [`list_open_documents`](#list_open_documents) | Supported |
| [`mesh_geometry`](#mesh_geometry) | Supported |
| [`mirror_feature`](#mirror_feature) | Supported |
| [`normal_to_sketch`](#normal_to_sketch) | Supported |
| [`open_document`](#open_document) | Supported |
| [`overlay_model`](#overlay_model) | Supported |
| [`pack_and_go`](#pack_and_go) | Supported |
| [`photo_to_model`](#photo_to_model) | Supported |
| [`present_model`](#present_model) | Supported |
| [`print_check`](#print_check) | Supported |
| [`probe_ray`](#probe_ray) | Supported |
| [`probe_rays`](#probe_rays) | Supported |
| [`probe_section`](#probe_section) | Supported |
| [`rebuild_references`](#rebuild_references) | Supported |
| [`recover_environment`](#recover_environment) | Supported |
| [`reference_axis`](#reference_axis) | Supported |
| [`reference_plane`](#reference_plane) | Supported |
| [`register_helpers`](#register_helpers) | Supported |
| [`rename_body`](#rename_body) | Supported |
| [`rename_feature`](#rename_feature) | Supported |
| [`render_sketch_svg`](#render_sketch_svg) | Supported |
| [`reorder_feature`](#reorder_feature) | Supported |
| [`reset_namespace`](#reset_namespace) | Supported |
| [`restart_solidworks`](#restart_solidworks) | Supported |
| [`restore_checkpoint`](#restore_checkpoint) | Supported |
| [`revolve_boss`](#revolve_boss) | Supported |
| [`rollback_to`](#rollback_to) | Supported |
| [`route_hose`](#route_hose) | Supported |
| [`run_transaction`](#run_transaction) | Supported |
| [`save_document`](#save_document) | Supported |
| [`section_screenshot`](#section_screenshot) | Supported |
| [`select_face_by_ray`](#select_face_by_ray) | Supported |
| [`server_memory`](#server_memory) | Supported |
| [`session_lease`](#session_lease) | Supported |
| [`set_body_color`](#set_body_color) | Supported |
| [`set_body_transparency`](#set_body_transparency) | Supported |
| [`set_face_colors`](#set_face_colors) | Supported |
| [`set_part_color`](#set_part_color) | Supported |
| [`set_sketch_plane`](#set_sketch_plane) | Supported |
| [`set_units`](#set_units) | Supported |
| [`set_view_orientation`](#set_view_orientation) | Supported |
| [`shell`](#shell) | Supported |
| [`show_body`](#show_body) | Supported |
| [`sketch_contour`](#sketch_contour) | Supported |
| [`solve_camera`](#solve_camera) | Supported |
| [`split_part_to_assembly`](#split_part_to_assembly) | Supported |
| [`suppress_features`](#suppress_features) | Supported |
| [`sync_model_graph`](#sync_model_graph) | Supported |
| [`take_screenshot`](#take_screenshot) | Supported |
| [`zoom_to`](#zoom_to) | Supported |

## Default tool details

### get_model_context

Start here: connect and read the active document, revision, parameters and bodies. Compact summary by default; components=[names] adds those component records, detail=full the whole map. include_source retrieves its editable program; check_edit_compatibility optionally checks unmanaged features. On a large multibody part a call after any change or save takes about a minute (exact extents of every body); a repeated call is fast.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | No | — | Part to describe instead of the active one |
| `include_source` | boolean | No | `false` |  |
| `source_path` | string | No | — | Absolute file for the embedded program; the answer then carries source_path and source_sha256 instead of the text. A file with other text is refused |
| `detail` | string | No | `"summary"` | full adds the complete component map and static API fields; revision answers the document, its revision and counts only, without the extents of every body enum: `["summary", "full", "revision"]` |
| `explain` | boolean | No | `false` | With detail=revision: what the revision is made of and what changed since the last commit |
| `parts` | boolean | No | `false` | With detail=revision: the revision of every part of an assembly |
| `components` | array | No | — | Component names whose records are added to the summary minItems: `1` maxItems: `32` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `verbose` | boolean | No | `false` | Return the complete answer instead of the compact one |
| `check_edit_compatibility` | boolean | No | `false` | Native feature walk for unmanaged changes; does not certify every definition |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### model_api_lookup

Look up shape constructor signatures, topics and examples; COM-free. Read 'cheatsheet' (3 KB) and 'pitfalls' first, then single topics; topic='all' returns the whole reference (about 165 KB). 'index' lists constructors and topics; a constructor ('sweep' or 'model.sweep') answers its text with an example that builds; also 'workflow', 'examples' (one snippet per constructor), 'templates' (vetted joints: peg and socket, inlay, hinge, collar), 'template:&lt;name&gt;' as code and 'python' (the helpers and traps of expert execute_python). An unknown topic answers did_you_mean. The limits topic gives numerical component, execution and draft budgets.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `topic` | string | No | `"index"` |  |

### execute_model_code

Build or edit native solids from Python using the injected model. Analyze is COM-free: predicted extents of every body in milliseconds (draft_views adds silhouettes; component_count and remaining_components show the budget, topic limits), so check proportions before a native build that takes minutes; with document_path it previews the edit plan. Create saves a new part. Edit needs document_path and a fresh expected_revision plus patch (exact replacements, preferred), code or code_path, or only parameters; a failed edit restores the saved part. Revert undoes the last edit. Preview (components=[names]) builds only those components and their inputs in a temporary part: seconds instead of a full build. Create and edit return views. Read warnings in every answer (stable warning_id, new=true when the last revision lacked it; topic warnings): TUBE_BEND_TOO_TIGHT, SURFACE_PATCH_*, LOFT_STEEP_SECTIONS and COPLANAR_UNION_CONTACT predict a native failure; NATIVE_BODY_INVALID means export_model will refuse the body.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `code` | string | No | — | maxLength: `150000` |
| `code_path` | string | No | — | Absolute UTF-8 program file read instead of code (exclusive with code and patch) |
| `patch` | array | No | — | Ordered exact replacements in the embedded program; each old occurs exactly once minItems: `1` maxItems: `64` Nested definition: see complete JSON schema. |
| `mode` | string | No | `"analyze"` | revert restores the state before the last edit (up to three back, seconds); preview builds components and their inputs in a temporary unsaved part enum: `["analyze", "create", "edit", "revert", "preview"]` |
| `components` | array | No | — | preview: components to build natively with their inputs minItems: `1` maxItems: `16` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `lease_token` | string | No | — | Token of session_lease while a lease holds |
| `accept_warnings` | array | No | — | Known harmless warnings left out of the answer (listed in accepted_warnings): {warning_id} or {code, component, min_gap_mm, reason} maxItems: `256` Nested definition: see complete JSON schema. |
| `output_path` | string | No | — | New absolute .SLDPRT path; required for create |
| `parameters` | object | No | — |  |
| `observe` | boolean | No | `true` | Views after create/edit: true (front, right, isometric) or false (none, saves 30-60 s on a large part) |
| `observe_views` | array | No | — | Other standard views after create/edit, e.g. ["front"] minItems: `1` maxItems: `6` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `observe_cameras` | array | No | — | Custom cameras after create/edit, as in observe_model maxItems: `6` Nested definition: see complete JSON schema. |
| `replace` | boolean | No | `false` | create over a part or an assembly a program made: the old one goes into its history (mode=revert puts it back); an open assembly that holds the part shows the new one |
| `to` | string | No | — | revert: a kept state by its pin or id (expert tool history) maxLength: `80` |
| `part_programs` | object | No | — | analyze with document_path of an assembly: {component: program file} of changed parts tried in it before they are built: overlaps (volume, place) and clearances against what they were |
| `poses` | array | No | — | part_programs: measure in these positions of the joints too, [{joint: degrees or mm} or {"pose": name of asm.pose}] minItems: `1` maxItems: `16` Nested definition: see complete JSON schema. |
| `resume` | boolean | No | `false` | create after a failed create of the same output_path: go on from its &lt;name&gt;.failed.SLDPRT, equal components stay |
| `checks_budget_sec` | number | No | — | Assembly create/edit: seconds its checks may take (default 180); a check the limit does not reach is skipped and a motion sweep it cuts short is partial (checks_partial, not_checked) minimum: `1` maximum: `3600` |
| `validation` | string | No | `"auto"` | edit: fast checks only the bodies this edit changed (kernel health, exact extents); full checks all, use it before delivery; auto (default) is fast when the edit changed fewer than half of the bodies (the answer says validation: fast (auto)); export_model checks every body enum: `["auto", "full", "fast"]` |
| `draft_views` | array | No | — | analyze only: COM-free silhouette images of the program in these views minItems: `1` maxItems: `6` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `draft_components` | array | No | — | analyze: predicted extents of these components too minItems: `1` maxItems: `32` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `draft_directory` | string | No | — | analyze: absolute directory for draft images |
| `verbose` | boolean | No | `false` | Return the complete answer instead of the compact one |
| `document_path` | string | No | — | Absolute saved part path; required for edit and revert, optional for analyze (edit plan) |
| `expected_revision` | string | No | — | Fresh revision; required for edit and revert |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |

### observe_model

Capture revision-bound native views at shared scale (default front, right, isometric; with cameras and no views, the cameras alone); restores the working camera afterward. components gives a close-up with context; cameras adds custom views; fit="content" crops empty margins; color_by="body" paints every body (of an assembly: every component, a section filled by component) its own colour; highlight=[components] tints them. For the user: hide, explode, opaque, section, labels and pose arrange an assembly in the pictures only, compare_with puts another model or an earlier state beside it. flat=true writes &lt;directory&gt;/&lt;view&gt;.png. sections adds targeted radial samples. return_images="inline" sends every frame at full size (hundreds of KB each): keep the default thumbnails and read the files you need.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `directory` | string | No | — | Optional absolute image directory; defaults beside the part |
| `document_path` | string | Yes | — | Absolute saved part path; an open document is activated, a closed one is opened |
| `expected_revision` | string | No | — | Fresh revision from get_model_context or the last answer; "current" (observe_model: the default) takes the revision the part has now |
| `components` | array | No | — | Shape component names to frame; consumed components must be addressed through their result minItems: `1` maxItems: `32` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `bodies` | array | No | — | Body names to frame, any part minItems: `1` maxItems: `256` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `sections` | array | No | — | Native radial samples (first outward hits) around center in the plane of normal, inside the single-body component minItems: `1` maxItems: `4` Nested definition: see complete JSON schema. |
| `views` | array | No | — | Standard views; default front, right, isometric when no cameras are given. Left out or [] with cameras: the cameras alone maxItems: `6` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `cameras` | array | No | — | Custom cameras {name, direction, up}: direction looks from the eye INTO the model (front [0,0,-1], right [-1,0,0], front-left with the eye at -X [0.55,-0.22,-1]); up defaults to [0,1,0]; box_mm [[min],[max]] or fit (all \| [bodies]) frames that camera, width its image; views and cameras together at most 6 maxItems: `6` Nested definition: see complete JSON schema. |
| `display` | string | No | `"current"` | Display mode of the frames; the user's mode is restored enum: `["current", "shaded", "shaded_edges"]` |
| `fit` | string | No | `"model"` | enum: `["model", "content"]` |
| `color_by` | string | No | `"none"` | enum: `["none", "body"]` |
| `highlight` | array | No | — | maxItems: `16` Nested definition: see complete JSON schema. |
| `hide` | array | No | — | Assembly: components left out of the pictures minItems: `1` maxItems: `64` Nested definition: see complete JSON schema. |
| `opaque` | array | No | — | Assembly: transparent components shown solid minItems: `1` maxItems: `64` Nested definition: see complete JSON schema. |
| `explode` | object | No | — | Assembly: {component: [dx, dy, dz]} mm |
| `section` | object | No | — | Cut view: {axis or plane, offset_mm}; the half towards the eye goes unless remove names it Nested definition: see complete JSON schema. |
| `labels` | object | No | — | Assembly: {component: text} beside the picture, a line to each; {"*": ""} names all |
| `pose` | object | No | — | Assembly: {joint: degrees or mm} or {"name": an asm.pose} |
| `compare_with` | string | No | — | Beside the views: a .SLDPRT, .SLDASM or program (.py) path, "previous", or a label of history |
| `flat` | boolean | No | `false` | Write &lt;directory&gt;/&lt;view&gt;.png directly; existing files are refused unless overwrite=true |
| `overwrite` | boolean | No | `false` | With flat=true, replace existing view files |
| `width` | integer | No | `1000` | minimum: `256` maximum: `2000` |
| `verbose` | boolean | No | `false` | Return the complete answer instead of the compact one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### measure_reference

Measure visible image extents in explicit pixel ROIs; COM-free, no CAD entities. With calibration, expected_mm and tolerance_mm each query returns check {delta_mm, passed: true/false/null}: batch 5-10 landmarks per approved view before delivery. Mark occluded boundaries unknown. A query with color measures one coloured element inside the figure (eyes, teeth). Not needed to start the first volume; this is not semantic segmentation.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `image_path` | string | Yes | — | Absolute local reference image path |
| `projection` | string | No | `"unknown"` | enum: `["front", "right", "top", "perspective", "unknown"]` |
| `queries` | array | Yes | — | minItems: `1` maxItems: `12` Nested definition: see complete JSON schema. |
| `calibration` | object | No | — | Nested definition: see complete JSON schema. |
| `background` | array | No | — | minItems: `3` maxItems: `3` Nested definition: see complete JSON schema. |
| `threshold` | integer | No | `32` | minimum: `9` maximum: `246` |
| `annotation_directory` | string | No | — | Optional absolute directory for annotated crop images |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### compare_reference

Compare the model silhouette with a reference image in seconds. The silhouette is drafted COM-free from code (before any native build) or from the saved part at document_path; source="native" uses the bodies as built and is the check before delivery. Returns IoU, size deltas, a level table of left/right extents in mm (worst first) and an overlay image; one call per approved orthographic view. image_path may also be a reference mesh (.stl/.obj/.ply) rendered in the view (transform places it). A silhouette misses everything inside it: compare_mesh checks details in 3D.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `image_path` | string | No | — | Absolute reference image (uniform background) or mesh .stl/.obj/.ply |
| `reference_mesh` | string | No | — | A reference mesh by the name compare_mesh uses (same as image_path) |
| `transform` | object | No | — | Mesh to model mm (Y up): matrix (4x4 rows) or translate, rotate_deg [x,y,z] (extrinsic X, Y, Z), scale (mm per unit); a Z-up mesh facing -Y: rotate_deg [-90,0,0] Nested definition: see complete JSON schema. |
| `view` | string | No | `"front"` | Orthographic view the reference shows enum: `["front", "back", "right", "left", "top", "bottom"]` |
| `code` | string | No | — | Shape program to draft instead of document_path maxLength: `150000` |
| `code_path` | string | No | — | Its absolute file instead of code |
| `document_path` | string | No | — | Saved part: its program is drafted, or with source=native its bodies measured; with source=native also an assembly (the visible bodies of its components) |
| `documents` | array | No | — | source=native: more saved parts in the coordinates of document_path, one silhouette of them all maxItems: `31` Nested definition: see complete JSON schema. |
| `source` | string | No | `"draft"` | native: tessellation of the built bodies enum: `["draft", "native"]` |
| `parameters` | object | No | — |  |
| `height_mm` | number | No | — | Real reference height; default the model height (proportions only) exclusiveMinimum: `0` |
| `levels` | integer | No | `24` | minimum: `4` maximum: `64` |
| `tolerance_mm` | number | No | `1.5` | A level passes when the model matches within this distance exclusiveMinimum: `0` |
| `align` | string | No | `"bbox"` | origin: the reference centre is model X=0 (Z=0 for side views) enum: `["bbox", "origin"]` |
| `background` | array | No | — | minItems: `3` maxItems: `3` Nested definition: see complete JSON schema. |
| `threshold` | integer | No | `32` | minimum: `9` maximum: `246` |
| `directory` | string | No | — | Absolute directory for the overlay image; defaults beside the part |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### inspect_model

Measure native geometry without images. Only the requested checks come back; bodies=[names] (or no check) adds body facts. body_pairs checks fits (each passed=true/false/null): zone limits a pair to a box, fit_check measures coaxial pins and holes, local_minima lists every near-contact place. interference={} checks every pair at once (overlaps, gaps below min_clearance_mm). precision=delivery adds exact bounds and kernel/feature health; precision=tessellation checks the STL of every body as export_model writes it. printability={}: does the model stand on its base, the thinnest wall and the overhangs that need support. smoothness={}: curvature, ripples and kinks of faces. On an assembly: interference and body_pairs of components, motion={moving, axis, angles|travel} turns or slides components without moving the model (margin, first contact), and checks="asm.check..." runs the checks of an assembly program without an edit: insertion, tool access, path, seating, passage of a wire, a mechanism driven by its mate.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute saved part path; an open document is activated, a closed one is opened |
| `expected_revision` | string | Yes | — | Fresh revision from get_model_context or the last answer; "current" (observe_model: the default) takes the revision the part has now |
| `components` | array | No | — | Shape component names minItems: `1` maxItems: `32` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `sections` | array | No | — | Radial samples as in observe_model minItems: `1` maxItems: `4` Nested definition: see complete JSON schema. |
| `bodies` | array | No | — | Body facts (box, volume, area, surface types, components) for these bodies maxItems: `64` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `body_pairs` | array | No | — | e.g. [{"id":"pin","a":{"body":"Stand"},"b":{"body":"FootL"},"min_clearance_mm":0.2,"fit_check":true}]; relation and tri-state clearance_check.passed (UNKNOWN never certifies a gap) minItems: `1` maxItems: `32` Nested definition: see complete JSON schema. |
| `interference` | object | No | — | Every pair at once: {bodies (default all), min_clearance_mm (0.1), max_pairs (200), include_internal (an assembly: also the bodies inside each component)}; pairs with boxes farther apart are skipped; an overlap of an assembly names its pairs of bodies with their boxes Nested definition: see complete JSON schema. |
| `insertion` | object | No | — | Does body slide into host along direction (its way in): blocked_share and blocked_at Nested definition: see complete JSON schema. |
| `precision` | string | No | `"summary"` | tessellation: open, non-manifold, duplicate and degenerate facets with their places enum: `["summary", "delivery", "tessellation"]` |
| `printability` | object | No | — | {} or {min_wall_mm (1.2), up (Y; -Y prints it upside down), up_direction ([x, y, z] instead of up), up_by_body ({body: axis or [x, y, z]}: each listed body printed its own way, support_by_body; the others with up), contact_tolerance_mm (0: gap to the plate that still supports), scale (print mm per model mm), accept: [{body \| component \| bbox, min_mm, label}] places meant to be thin, overhang_deg (45: steepest overhang from the vertical printed without support), bridge_max_mm (10: a flat ceiling held on both sides of a span up to this is a bridge, not an overhang; 0 none), min_slot_mm (0.4: narrow_slots below it)} Nested definition: see complete JSON schema. |
| `smoothness` | object | No | — | {} or {bodies: [names] (default all), grid (12: samples per side of a face), edges (true)}: curvature range and ripples of every curved face, and how neighbouring faces meet (corner, kink, tangent, smooth) Nested definition: see complete JSON schema. |
| `motion` | object | No | — | Assembly: {moving: [components], axis: {component, feature} (axis or port) or {point, direction} mm, angles: [deg] or travel: [mm], min_clearance_mm, ignore: [[a, b]]}. Part: {joints: [{name, bodies: [names], axis: {point, direction} \| {port} \| {feature}, angles or travel, parent (a joint it rides on)}], pose: {joint: position} (the others held there, default 0), documents: [parts in the same coordinates], min_clearance_mm, ignore: [[body, body]]}: each joint swept on copies, first_contact, contacts and margin_mm per joint Nested definition: see complete JSON schema. |
| `checks` | string | No | — | Assembly: asm.check statements, components by name: asm.check.insertion('lid-1', direction=(0,0,-1), distance=40); access, path, seating(), passage(start, end, diameter=2), motion(mate=, values=); asm.joint and asm.pose may stand before them minLength: `1` maxLength: `20000` |
| `verbose` | boolean | No | `false` | Return the complete answer instead of the compact one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### export_model

Publish checked SLDPRT, STEP, per-body STL (stl/&lt;BodyName&gt;.stl, stable across rebuilds), print files (print/stl in print orientation and, with Bambu Studio installed, a checked Bambu project with plates by colour; print=false turns them off) and manifest to a new directory from a saved clean part; replace=true republishes over its own earlier delivery. Preserves source; strict raw STL validation by default. Export success does not certify likeness, parameter cycling or print-process readiness.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute saved part path; an open document is activated, a closed one is opened |
| `expected_revision` | string | Yes | — | Fresh revision from get_model_context (detail="revision" is enough) or the last answer; a delivery is bound to an exact revision, so "current" is refused |
| `directory` | string | Yes | — | New absolute delivery directory, or with replace=true an earlier export_model delivery |
| `verbose` | boolean | No | `false` | Return the complete answer instead of the compact one |
| `replace` | boolean | No | `false` | Atomically replace a directory holding only an earlier export_model delivery; any other is refused (OUTPUT_EXISTS) |
| `expected_bodies` | array | No | — | minItems: `1` maxItems: `1000` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `step` | boolean | No | `true` | false: no STEP (a delivery for printing only) |
| `print` | boolean | No | `true` | Print files: print/stl/&lt;body&gt;.stl in print orientation (bottom on z=0) and, with Bambu Studio installed, print/&lt;name&gt;.3mf with plates by colour, AMS plates for model.print_group, OPTION plates, the read check and plates.png; false writes none |
| `print_settings` | object | No | — | {project (false: print STL only), printer, process, filament (Bambu system presets), gap_mm, template_3mf (a project saved by Bambu Studio), bambu_check (open and save it with the Bambu Studio command line in a 4 GB / 180 s job), title, colour_tolerance (12: shades closer than this RGB distance print with one filament, colours_merged names them; 0 keeps every shade apart)} Nested definition: see complete JSON schema. |
| `max_bodies` | integer | No | `64` | Raise the body limit for a part of more than 64 bodies (every body is checked and written) minimum: `1` maximum: `1000` |
| `deviation_mm` | number | No | `0.02` | minimum: `0.001` maximum: `0.1` |
| `mesh_cleanup` | string | No | `"none"` | bounded: after strict validation fails, weld seams, fix local winding and drop duplicate or zero-area facets, only if the result is closed and manifold; never fills holes; raw STL and audit kept enum: `["none", "bounded"]` |
| `appearance` | boolean | No | `false` | Colours: STEP AP214 with face colours and model.3mf with colours and objects named after the bodies; system options are restored |
| `diagnostics_directory` | string | No | — | NEW absolute directory for the raw failed STL and facet diagnostics (default a new temporary folder); created only on mesh rejection |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### compare_mesh

Compare the built bodies with a reference 3D mesh (STL/OBJ/PLY) both ways in model mm: mean/p95/max distance and clusters beyond tolerance_mm (MODEL_OUTSIDE_REFERENCE, REFERENCE_NOT_COVERED), plus what distances hide: ORIENTATION (turned face), DETAIL_MISMATCH, SUBTOL_SYSTEMATIC, CREASE_SHIFT/MISSING/EXTRA with section profile rows; each names body and components. An assembly (or a part with documents) is compared as one model: bodies are labelled &lt;component&gt;:&lt;body&gt;. accept keeps intended differences out of max and clusters; baseline="last" says what improved or got worse. Everything in details_path; heat maps tint below tolerance. 15-40 s.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute saved part or assembly path |
| `documents` | array | No | — | More saved parts in the coordinates of document_path, compared as one model (bodies &lt;part file&gt;:&lt;body&gt;) maxItems: `31` Nested definition: see complete JSON schema. |
| `expected_revision` | string | No | — |  |
| `reference_mesh` | string | No | — | Absolute path of the reference mesh (or reference_meshes) |
| `reference_meshes` | array | No | — | Several meshes as one reference (the halves of a glued part; the parts of an assembly, each at the component it names, in part mm): references says what is not in the model minItems: `1` maxItems: `64` Nested definition: see complete JSON schema. |
| `ignore_inside` | boolean | No | `false` | Leave out reference faces inside the model |
| `clusters` | string | No | `"significant"` | all: no area threshold enum: `["significant", "all"]` |
| `transform` | object | No | — | Mesh to model mm (Y up): matrix (4x4 rows) or translate, rotate_deg [x,y,z] (extrinsic X, Y, Z), scale (mm per unit); a Z-up mesh facing -Y: rotate_deg [-90,0,0] Nested definition: see complete JSON schema. |
| `align` | string | No | `"none"` | translation fits the remaining shift (fitted_alignment) enum: `["none", "translation"]` |
| `tolerance_mm` | number | No | `0.3` | maximum: `50` exclusiveMinimum: `0` |
| `bodies` | array | No | — | Nested definition: see complete JSON schema. |
| `exclude` | array | No | — | Zones left out on both surfaces, e.g. [{"bbox": [[-21,140,-27],[21,218,27]]}] maxItems: `32` Nested definition: see complete JSON schema. |
| `include` | array | No | — | Compare only inside these zones maxItems: `32` Nested definition: see complete JSON schema. |
| `accept` | array | No | — | Intended differences, e.g. [{"component": "WaistBore", "max_mm": 12, "reason": "joint"}] maxItems: `32` Nested definition: see complete JSON schema. |
| `metrics` | array | No | — | Nested definition: see complete JSON schema. |
| `normal_threshold_deg` | number | No | `8` | minimum: `0.5` maximum: `60` |
| `crease_angle_deg` | number | No | `25` | minimum: `5` maximum: `150` |
| `crease_step_mm` | number | No | — | minimum: `0.2` maximum: `20` |
| `sections` | object | No | — | Station table in details_path: {axis, from, to, step} or {axis, offsets}, optional zone, window_mm, min_turn_deg |
| `baseline` | string | No | — | "last" or an earlier details_path |
| `feature_images` | array | No | — | Nested definition: see complete JSON schema. |
| `visible_only` | boolean | No | `false` |  |
| `ignore_interfaces` | boolean | No | `false` | Leave out contacts between model bodies |
| `views` | array | No | — | Heat map views (default front, right, top; [] none) Nested definition: see complete JSON schema. |
| `directory` | string | No | — |  |
| `sample_spacing_mm` | number | No | — | Default 0.35, finer on small parts minimum: `0.05` maximum: `10` |
| `max_clusters` | integer | No | `20` | minimum: `1` maximum: `100` |
| `verbose` | boolean | No | `false` | Return the complete answer instead of the compact one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### section_reference

Cut the built bodies and a reference 3D mesh with one plane in model coordinates: segment counts, how far each section is from the other (mean, max and where) and an overlay image (blue reference, red model).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute saved part path |
| `expected_revision` | string | No | — | Optional fresh revision |
| `reference_mesh` | string | Yes | — | Absolute path of the reference mesh |
| `transform` | object | No | — | Mesh to model mm (Y up): matrix (4x4 rows) or translate, rotate_deg [x,y,z] (extrinsic X, Y, Z), scale (mm per unit); a Z-up mesh facing -Y: rotate_deg [-90,0,0] Nested definition: see complete JSON schema. |
| `plane` | object | Yes | — | {axis, offset_mm} or {origin, normal}, e.g. {"axis": "Y", "offset_mm": 190} Nested definition: see complete JSON schema. |
| `zone` | array | No | — | Cut both sections to this box and frame on it Nested definition: see complete JSON schema. |
| `bodies` | array | No | — | minItems: `1` maxItems: `64` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `directory` | string | No | — |  |
| `verbose` | boolean | No | `false` | Return the complete answer instead of the compact one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### probe_reference

Measure the reference mesh itself, COM-free. mode: render (shaded views and cameras, zone close-up; with document_path the model beside it), sections (per station creases with turn, straight runs with slope, crossings), height_map (zone and direction: heights, slopes, base plane, RECESS/BUMP with extent and depth, values at points), feature_lines (crease lines: length, turn, convex or valley), fit (plane/sphere/cylinder/cone/torus in a zone: parameters, rms, best), components, symmetry, nodes (the meshes of a GLB/glTF scene; pick one with meshes=[{path, node, label}]), planes (flat regions: normal, offset, area, outline), centerline (axis and radius of a tube in a zone), outline (frame Front/Top/Right or {origin, normal, x_dir}: projection, or section=true, as polygons for model.outline). Model mm after transform; fit_size_mm scales an unscaled reference.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `reference_mesh` | string | Yes | — | Absolute path of the reference mesh |
| `mode` | string | Yes | — | enum: `["render", "sections", "height_map", "feature_lines", "fit", "components", "symmetry", "outermost_part_map", "nodes", "planes", "centerline", "outline"]` |
| `section` | boolean | No | — | outline: cut by the frame plane instead of projecting |
| `fit_size_mm` | number | No | — | Scale the reference so its largest extent is this (a GLB without units); the answer gives the scale exclusiveMinimum: `0` |
| `transform` | object | No | — | Mesh to model mm (Y up): matrix (4x4 rows) or translate, rotate_deg [x,y,z] (extrinsic X, Y, Z), scale (mm per unit); a Z-up mesh facing -Y: rotate_deg [-90,0,0] Nested definition: see complete JSON schema. |
| `meshes` | array | No | — | More parts [{path, label, transform}]: one reference; outermost_part_map labels maxItems: `16` Nested definition: see complete JSON schema. |
| `frame` | object | No | — | height_map, outermost_part_map: {origin,u,v,w} as probe_model; outline: {plane: Front\|Top\|Right} or {origin, normal, x_dir} |
| `box` | array | No | — | With frame: [a0,a1,b0,b1] Nested definition: see complete JSON schema. |
| `zone` | array | No | — | [[min x,y,z],[max x,y,z]]; required for height_map and fit Nested definition: see complete JSON schema. |
| `views` | array | No | — | Nested definition: see complete JSON schema. |
| `cameras` | array | No | — | Custom cameras {name, direction, up}: direction looks from the eye INTO the model (front [0,0,-1], right [-1,0,0], front-left with the eye at -X [0.55,-0.22,-1]); up defaults to [0,1,0] maxItems: `6` Nested definition: see complete JSON schema. |
| `size` | integer | No | `900` | minimum: `256` maximum: `1600` |
| `sections` | object | No | — | {axis, from, to, step} or {axis, offsets}; optional window_mm, min_turn_deg, at {"x": [0]} (crossings), polylines, polyline_tolerance_mm, max_runs |
| `direction` | string | No | `"+Z"` | enum: `["+X", "-X", "+Y", "-Y", "+Z", "-Z"]` |
| `step_mm` | number | No | — |  |
| `points` | array | No | — | height_map: in-plane points to read Nested definition: see complete JSON schema. |
| `threshold_mm` | number | No | — | height_map: recess/bump depth; default scales with the zone |
| `base` | string | No | `"plane"` | height_map: quadratic for a curved face enum: `["plane", "quadratic"]` |
| `crease_angle_deg` | number | No | `25` | minimum: `5` maximum: `150` |
| `max_lines` | integer | No | `20` | minimum: `1` maximum: `100` |
| `fit` | array | No | — | Nested definition: see complete JSON schema. |
| `inlier_mm` | number | No | — |  |
| `limit` | integer | No | `30` | minimum: `1` maximum: `200` |
| `axes` | array | No | — | Nested definition: see complete JSON schema. |
| `image` | boolean | No | — | Also return an image (render always does) |
| `directory` | string | No | — |  |
| `document_path` | string | No | — | render: part drawn beside the reference |
| `expected_revision` | string | No | — |  |
| `bodies` | array | No | — | Nested definition: see complete JSON schema. |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### probe_model

Measure the built part read-only in a frame of your own (source="draft": the drafted program, COM-free). mode: rays (hits, body, component); height_map (rays from origin + a*u + b*v along w: depths, base plane, RECESS/BUMP, values at points, npz, image); sections (polylines per body in a plane: outer loops, holes, areas); diff_reference (model and reference mesh height maps in one frame: difference stats, regions beyond tolerance_mm, image).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `mode` | string | Yes | — | enum: `["rays", "height_map", "sections", "diff_reference"]` |
| `document_path` | string | No | — | Absolute saved part path; an open document is activated, a closed one is opened |
| `expected_revision` | string | No | — |  |
| `source` | string | No | — | native (default): the built part; draft: the program (code, or the one of document_path). rays are native enum: `["native", "draft"]` |
| `code` | string | No | — | draft: a program instead of document_path maxLength: `150000` |
| `code_path` | string | No | — | its absolute file instead of code |
| `parameters` | object | No | — |  |
| `rays` | array | No | — | [{"origin": [x,y,z], "direction": [x,y,z]}] minItems: `1` maxItems: `1000` Nested definition: see complete JSON schema. |
| `hits` | string | No | `"first"` | enum: `["first", "all"]` |
| `frame` | object | No | — | w defaults to u x v; the plane in front of the surfaces Nested definition: see complete JSON schema. |
| `box` | array | No | — | [a0, a1, b0, b1] mm along u, v (sections: the window in the plane) minItems: `4` maxItems: `4` Nested definition: see complete JSON schema. |
| `step_mm` | number | No | — | exclusiveMinimum: `0` |
| `points` | array | No | — | maxItems: `64` Nested definition: see complete JSON schema. |
| `threshold_mm` | number | No | — | exclusiveMinimum: `0` |
| `base` | string | No | `"plane"` | height_map: quadratic for a curved face enum: `["plane", "quadratic"]` |
| `precision` | string | No | `"exact"` | maps: tessellation (0.01 mm chords) takes seconds, exact rays minutes enum: `["exact", "tessellation"]` |
| `plane` | object | No | — | Nested definition: see complete JSON schema. |
| `reference_mesh` | string | No | — |  |
| `transform` | object | No | — | Mesh to model mm (Y up): matrix (4x4 rows) or translate, rotate_deg [x,y,z] (extrinsic X, Y, Z), scale (mm per unit); a Z-up mesh facing -Y: rotate_deg [-90,0,0] Nested definition: see complete JSON schema. |
| `tolerance_mm` | number | No | `0.1` | exclusiveMinimum: `0` |
| `bodies` | array | No | — | minItems: `1` maxItems: `64` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `image` | boolean | No | `true` |  |
| `directory` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### get_request_status

COM-free durable receipt lookup by idempotency_key (request_receipt.key of a mutation answer). Historical evidence only; never executes or retries CAD.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `idempotency_key` | string | Yes | — | minLength: `1` maxLength: `256` |

### wait_operation

Collect a long operation: COM-free bounded wait by operation_id. While it runs returns a short status RUNNING (elapsed_sec, stage, progress); once it finishes returns exactly the result of the original tool, including views. Never cancels, repeats or alters the operation. Sends MCP progress notifications while it waits.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `operation_id` | string | Yes | — | minLength: `1` |
| `wait_sec` | number | No | — | Seconds this call waits: at most 45 for an unknown client, 170 (default 115) in the Claude desktop app, 1200 (default 600) in Claude Code (get_executor_status: client). Call again while RUNNING minimum: `0` maximum: `1200.0` |

### get_executor_status

COM-free executor status, safe while SolidWorks is busy: busy=true is running work (use wait_operation), quarantined=true an unknown outcome. Reports server.version, code_changed_since_start (true: reconnect to load new code), the client and its wait limit, and SolidWorks memory. With operation_id adds its status and result_summary.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `operation_id` | string | No | — |  |
| `verbose` | boolean | No | `false` | Include the complete retained result of operation_id |

### reconcile_session

Only for an unknown outcome (quarantined session): inspect native state by the journal operation_id; not needed after a finished long operation. Never replays the command; an orphaned COM worker needs a verified SolidWorks restart.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `operation_id` | string | Yes | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### expert_tools

Discover expert operations: list with optional query (a word or a category: sketch, geometry, reference, view, export, appearance, session, document, raw_api, measure, presentation, checkpoint, features), describe one schema (brief=true: argument names and types), then call with nested arguments. Covers colours (set_face_colors, set_body_color), export_file, open/close_document, restart_solidworks, get_session_report, a turntable of the model for screen recording (present_model), checkpoints of a part (create_checkpoint, restore_checkpoint), the feature tree (feature_health: errors and broken references; delete_features: the named features only, dependents listed first; suppress_features, set_sketch_plane, group_features, reorder_feature, rollback_to), custom features and raw API (execute_python, checkpoint=true for a way back). DEPRECATED entries name replacements. execution_timeout_sec and return_images of the called tool go inside arguments. Read model_api_lookup("python") before execute_python.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `action` | string | No | `"list"` | enum: `["list", "describe", "call"]` |
| `query` | string | No | — | Case-insensitive literal substring of the tool name or description. Use one keyword or a tool name. |
| `name` | string | No | — |  |
| `brief` | boolean | No | — | describe: argument names and types only |
| `arguments` | object | No | — |  |
| `lease_token` | string | No | — | call: the token of session_lease while a lease holds |


## Expert tool details

### add_dimensions_batch

Add driving dimensions in one rebuild with verified values and atomic rollback. Suppresses/restores the value-entry dialog and fits an activated sketch.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | Yes | — |  |
| `dimensions` | array | Yes | — | Dimension requests Nested definition: see complete JSON schema. |
| `suppress_modify_dialog` | boolean | No | `true` |  |
| `rebuild` | string | No | — | enum: `["once", "none"]` |
| `rollback_on_failure` | boolean | No | `true` |  |
| `guard_policy` | string | No | — | enum: `["operation_scoped", "session_scoped", "leave_disabled"]` |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### advanced_cut

Create a verified Cut-Extrude; scope_bodies confines multibody cuts. Ray references require visible faces; auto_flags resolves supported direction flags. expected_bbox guards the affected region and expected_merge_bodies guards scope. Distances use user units.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | No | — |  |
| `end_condition` | string | No | `"blind"` |  |
| `depth` | number | No | `10` |  |
| `direction_flip` | boolean | No | `false` |  |
| `offset_reverse` | boolean | No | `false` |  |
| `translate_surface` | boolean | No | `false` |  |
| `start_condition` | string | No | `"sketch_plane"` |  |
| `start_offset` | number | No | `0` |  |
| `flip_start_offset` | boolean | No | `false` |  |
| `ref_face_ray` | object | No | — |  |
| `start_face_ray` | object | No | — |  |
| `scope_bodies` | array | No | — | Body names to limit the cut to (Mark=8) Nested definition: see complete JSON schema. |
| `normal_cut` | boolean | No | `false` |  |
| `optimize_geometry` | boolean | No | `false` |  |
| `feature_name` | string | No | — | Rename the created feature. ACTUAL name is returned (auto-suffix _2 on collision + warning) |
| `auto_verify` | boolean | No | `true` |  |
| `auto_flags` | boolean | No | `false` | Try flag combinations and pick the one that yields a live feature |
| `expected_bbox` | object | No | — | Guard zone {'min':[x,y,z],'max':[x,y,z],'tolerance':0.5} in user units: a scoped cut checks the newly affected profile/sweep region instead of the full connected face grid; violation rolls back |
| `expected_merge_bodies` | array | No | — | Bodies ALLOWED to be merged/swallowed; any other merged body rolls the feature back with an error Nested definition: see complete JSON schema. |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### advanced_extrude

Create a verified Boss-Extrude with explicit start/end conditions. merge=false creates a separate body; ray references require visible faces. depth is the offset for offset_from_surface. expected_bbox/expected_merge_bodies guard placement; auto_flags resolves supported direction flags.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | No | — | Profile sketch (last sketch if omitted) |
| `end_condition` | string | No | `"blind"` |  |
| `depth` | number | No | `10` | Depth (or offset distance for offset_from_surface) |
| `direction_flip` | boolean | No | `false` |  |
| `offset_reverse` | boolean | No | `false` |  |
| `translate_surface` | boolean | No | `false` |  |
| `merge` | boolean | No | `true` | Merge result (False = new body) |
| `start_condition` | string | No | `"sketch_plane"` |  |
| `start_offset` | number | No | `0` |  |
| `flip_start_offset` | boolean | No | `false` |  |
| `ref_face_ray` | object | No | — | Ray to pick end-condition reference face (Mark=1) |
| `start_face_ray` | object | No | — | Ray to pick start-condition reference face (Mark=32) |
| `feature_name` | string | No | — | Rename the created feature. ACTUAL name is returned (auto-suffix _2 on collision + warning) |
| `auto_verify` | boolean | No | `true` |  |
| `auto_flags` | boolean | No | `false` | Try flag combinations (direction_flip/offset_reverse/flip_start) and pick the one that yields a live feature |
| `expected_bbox` | object | No | — | Guard zone {'min':[x,y,z],'max':[x,y,z],'tolerance':0.5} in user units: if the created feature's bbox falls outside, it is rolled back with an error. Combine with auto_flags to search for the combo landing in the right zone |
| `expected_merge_bodies` | array | No | — | Bodies ALLOWED to be swallowed by the merge; if any other body merges, the feature is rolled back with an error Nested definition: see complete JSON schema. |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### analyze_sketch_dof

Explain under/over-definition per entity: coordinates, free motions, connectivity, minimal recommendations, conflict candidates, and Fix-quality warnings.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | Yes | — |  |
| `include_recommendations` | boolean | No | `true` |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### apply_colour_rules

Colour the faces of a part again by the rules it keeps (set_face_colors keep=true), after the appearance of its shape program: faces a cut, split line or rebuild made new get their colour back. execute_python that changes the tree, delete_features and shape edits do this by themselves. Does not save.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### bind_mesh

Bind a mesh to a saved part that holds only graphics bodies (a bought part imported as STL), so that every assembly measures it: clearance, interference and motion. stl is the file it came from; its box must be that of the part (MESH_EXTENTS_DIFFER names the shift or the scale). Without stl the mesh is read from SolidWorks. Writes &lt;part&gt;.mesh.stl beside the part.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute path of the .SLDPRT |
| `stl` | string | No | — | Absolute path of the STL, 3MF, OBJ or PLY file |
| `units` | string | No | `"mm"` | enum: `["mm", "cm", "m", "inch"]` |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### blueprint

A scanned drawing laid on a view of the model, without SolidWorks. The first call gives image, view and points {px, mm: [right, up]} (or model: [x, y, z]): the scan is straightened (turned, stretched, taken at a slant) with the error of every point, and kept under name. Later calls need the name only: window=[right0, up0, right1, up1] in mm shows what is drawn there with a mm grid; documents lists lines_without_edge (drawn, but the model has no edge within max_gap_mm) and edges_without_line, with their ends in mm and a picture; refine=true first moves the fit so that the edges of the model lie on the drawn lines (points clicked 2-3 pixels off are enough then).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — | One name for one view of a sheet minLength: `1` maxLength: `64` |
| `image` | string | No | — | Absolute path of the scan (first call) |
| `view` | string | No | — | View of the model the drawing shows (default front) enum: `["front", "back", "right", "left", "top", "bottom"]` |
| `points` | array | No | — | minItems: `2` maxItems: `200` Nested definition: see complete JSON schema. |
| `fit` | string | No | `"auto"` | similarity: turned; affine: also stretched; homography: also seen at a slant enum: `["auto", "similarity", "affine", "homography"]` |
| `window` | array | No | — | minItems: `4` maxItems: `4` Nested definition: see complete JSON schema. |
| `documents` | array | No | — | minItems: `1` maxItems: `64` Nested definition: see complete JSON schema. |
| `max_gap_mm` | number | No | `1` | exclusiveMinimum: `0` |
| `min_length_mm` | number | No | `2` | Shorter lines and edges are not listed exclusiveMinimum: `0` |
| `refine` | boolean | No | `false` |  |
| `width` | integer | No | `1600` | minimum: `256` maximum: `4000` |
| `directory` | string | No | — | Absolute folder of the pictures |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### body_volume

Read native volume, surface area and centre of mass for one body, or all bodies if name is omitted.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | No | — | Body name (all bodies if omitted) |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### break_external_references

Break the external references of the active (or named) part once (Insert Part and other links): its bodies stay as they are and it opens without the references dialog; it then no longer follows its source. A checkpoint first; the answer proves no body changed (faces, box, volume) or refuses with BREAK_CHANGED_GEOMETRY and the restore. insert_features=true also inserts the source features and rebuilds the whole tree (it hung a 1260-feature part): only with confirm_insert_features=true. Does not save.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | No | — | Absolute path of the part. Default: the active document |
| `insert_features` | boolean | No | `false` |  |
| `confirm_insert_features` | boolean | No | `false` |  |
| `checkpoint` | boolean | No | `true` |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### cancel_operation

Ask a long operation to stop between two native SolidWorks calls (COM-free, answers at once): operation_id of a RUNNING answer, or none for the operation that runs now. The checks of an assembly stop with reason CANCELLED and keep what they measured; a create or edit that stops fails with OPERATION_CANCELLED and the document goes back; a motion sweep, an export and a script that calls progress() stop at their next step. A queued operation is withdrawn. The native call that runs now always ends first. Collect the answer with wait_operation.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `operation_id` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### chamfer_edges

Distance-angle chamfer. Edges picked by rays (edge_rays, hit only VISIBLE bodies) or pre-selected. distance in user units, angle in degrees. Auto-verifies the result. In a shape program use model.chamfer.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `distance` | number | No | `2` |  |
| `angle` | number | No | `45` |  |
| `edge_rays` | array | No | — | Rays selecting edges Nested definition: see complete JSON schema. |
| `feature_name` | string | No | — |  |
| `auto_verify` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### check_clearance

Measure two named bodies in user units; containment counts as overlap. min_clearance fails the check on insufficient gap or overlap. Use inspect_model(body_pairs) for batched revision-bound queries with lower/upper bounds.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `body_a` | string | Yes | — |  |
| `body_b` | string | Yes | — |  |
| `min_clearance` | number | No | — | Required clearance in user units; below it -&gt; success=false |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### circular_pattern

Circular pattern of feature(s) about an axis (axis_entity name or axis_edge_ray). angle in degrees. Auto-verifies. In a shape program use model.pattern(count=, axis=, center=).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `seed_features` | array | Yes | — | Nested definition: see complete JSON schema. |
| `axis_entity` | string | No | — | Reference axis / circular edge name |
| `axis_edge_ray` | object | No | — |  |
| `count` | integer | No | `4` |  |
| `angle` | number | No | `360` |  |
| `equal_spacing` | boolean | No | `true` |  |
| `reverse` | boolean | No | `false` |  |
| `feature_name` | string | No | — |  |
| `auto_verify` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### clear_colour_rules

Remove colour rules a part keeps: those with the given labels, or all of them. The faces keep their colours; the part is not saved.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `labels` | array | No | — | Labels of the rules to remove; omitted: all minItems: `1` maxItems: `256` Nested definition: see complete JSON schema. |
| `document_path` | string | No | — | Absolute path of the part. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### close_document

Close the active document, or the open document of document_path (found by its path, not activated); save=false discards unsaved changes. The answer names the document closed and whether it had unsaved changes (was_dirty). Reopen the saved file only when an intentional rollback is needed.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `save` | boolean | No | `false` | Save before closing |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the open document to close; it is not activated, and the active document stays active unless it is this one. A path that is not open is refused (DOCUMENT_NOT_OPEN, nothing closed). Omitted: the active document |

### close_sketch

Close/exit the active sketch.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### compare_body_silhouette_to_image

Compare selected native body mesh silhouettes with a calibrated image transform. Returns symmetric deviations and overlays; native capture and raster comparison use separate bounded workers. Best-fit alignment and screenshot segmentation are diagnostic opt-ins. For the ordinary likeness check of a whole model use compare_reference(source="native"): one call, no transform; this tool remains for a subset of bodies, line drawings and an explicit affine transform.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `reference_image` | string | Yes | — |  |
| `screenshot_path` | string | Yes | — |  |
| `orientation` | string | No | — | enum: `["front", "back", "right", "left", "top", "bottom"]` |
| `bodies` | array | No | — | Nested definition: see complete JSON schema. |
| `candidate_source` | string | No | `"native_mesh"` | enum: `["native_mesh", "screenshot_segmentation"]` |
| `mesh` | object | No | — | Native mesh quality, deviation_mm, angle_tolerance_deg and max_triangles settings Nested definition: see complete JSON schema. |
| `reference_mode` | string | No | `"filled_silhouette"` | enum: `["filled_silhouette", "technical_drawing", "line_drawing", "trace_as_is"]` |
| `contour_selection` | object | No | — | Reference ROI/topology selection Nested definition: see complete JSON schema. |
| `transform` | object | No | — | native_mesh model-mm-to-reference-pixel 3x3 affine matrix and required reference mm_per_pixel; allow_bbox_fit is diagnostic Nested definition: see complete JSON schema. |
| `tolerance` | object | No | — | draft/balanced/strict IoU, Hausdorff and segmentation-confidence thresholds Nested definition: see complete JSON schema. |
| `outputs` | object | No | — | Overlay/report paths Nested definition: see complete JSON schema. |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### compare_sketch_to_image

DEPRECATED: use compare_sketch_to_reference. Duplicate alias of compare_sketch_to_reference. Compatibility calls remain available; describe for migration details.

**Migration:**

```json
{
  "deprecated": true,
  "catalog_since": "6.24.0",
  "callable": true,
  "replacements": [
    "compare_sketch_to_reference"
  ],
  "reason": "Duplicate alias of compare_sketch_to_reference.",
  "migration": "Same comparison arguments; use compare_sketch_to_reference."
}
```

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | Yes | — |  |
| `image_path` | string | Yes | — |  |
| `transform` | object | No | — | Calibration transform Nested definition: see complete JSON schema. |
| `tolerance` | object | No | — | Quality profile and explicit metric thresholds Nested definition: see complete JSON schema. |
| `outputs` | object | No | — | PNG/SVG/report artifacts Nested definition: see complete JSON schema. |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### compare_sketch_to_reference

Compare actual CAD contours with a calibrated image/mask without automatic best-fit. Returns symmetric errors, per-entity attribution and overlays. CAD export runs on STA; raster metrics run in an isolated worker.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | Yes | — |  |
| `reference_image` | string | Yes | — |  |
| `transform` | object | No | — | saved calibration or explicit pixel-to-sketch matrix Nested definition: see complete JSON schema. |
| `tolerance` | object | No | — | draft/balanced/strict profile, explicit mean_mm, p95_mm, max_mm, min_iou/min_line_support, sampling Nested definition: see complete JSON schema. |
| `outputs` | object | No | — | overlay/png_preview, svg_overlay and report paths Nested definition: see complete JSON schema. |
| `contour_selection` | object | No | — | Reference segmentation Nested definition: see complete JSON schema. |
| `image_mode` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### compare_sketches

Compare two sketches directly as vector geometry with symmetric distances and entity-linked error ranking.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `reference_sketch` | string | Yes | — |  |
| `candidate_sketch` | string | Yes | — |  |
| `tolerance` | object | No | — | mean/p95/max/sample tolerances Nested definition: see complete JSON schema. |
| `unit` | string | No | — |  |
| `report_path` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### connect_solidworks

Connect to SolidWorks (launches it if needed). Disables the Freeze Bar and reports any modal dialog. Most other tools auto-connect, so calling this is optional.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### create_checkpoint

Copy the active (or named) saved part to a checkpoint: its saved bytes in about a second, or a silent SaveAs copy when it has unsaved changes (up to a minute and a half on a part of 1500 features: save_document first). restore_checkpoint(checkpoint_id) puts it back; list_checkpoints shows those of a part (the last 10 are kept, per part). execute_python(checkpoint=true) takes one before a script and names it when the script fails.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `label` | string | No | — | What the checkpoint is for maxLength: `120` |
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### create_multibody_insert

Create an insert and scoped host pocket from explicit profiles with clearance verification and rollback. Useful for planar profile fits in a hand-built part. An insert cut out of the host itself (its top the host surface, the floor at a depth, a sheet or a plane) is the execute_python helper insert_and_pocket (model_api_lookup python_build). In a shape program start from a template (model_api_lookup: template:inlay, template:pin_socket, template:curved_inlay); model.surface_patch handles supported curved skins.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `insert_sketch` | object | Yes | — | Insert profile Nested definition: see complete JSON schema. |
| `insert_extrude` | object | Yes | — | Insert boss Nested definition: see complete JSON schema. |
| `host_body` | string | Yes | — |  |
| `insert_body` | string | Yes | — |  |
| `clearance` | number | Yes | — |  |
| `clearance_tolerance` | number | No | — |  |
| `pocket_sketch` | object | No | — | Optional explicit pocket profile Nested definition: see complete JSON schema. |
| `pocket_cut` | object | No | — | Scoped cut args Nested definition: see complete JSON schema. |
| `checkpoint` | boolean | No | — |  |
| `save_path` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | — |  |
| `idempotency_key` | string | No | — |  |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### create_new_assembly

Create a new assembly document.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### create_new_part

Create a new part document.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### create_parametric_sketch

Create named primitives, relations, dimensions and equations atomically with one rebuild, topology checks and rollback. Automatically verifies 2D working-view orientation and fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — |  |
| `plane` | string | No | — | enum: `["Front", "Top", "Right"]` |
| `unit` | string | No | — |  |
| `entities` | array | Yes | — | Entities with stable id and type Nested definition: see complete JSON schema. |
| `constraints` | array | No | — | Topological/geometric relations Nested definition: see complete JSON schema. |
| `dimensions` | array | No | — | Batch dimensions Nested definition: see complete JSON schema. |
| `equations` | array | No | — | Dimension equations Nested definition: see complete JSON schema. |
| `solve` | object | No | — | Definition target and guard policy Nested definition: see complete JSON schema. |
| `validation` | object | No | — | Contour/entity limits Nested definition: see complete JSON schema. |
| `transaction` | object | No | — | Rollback/checkpoint policy Nested definition: see complete JSON schema. |
| `idempotency_key` | string | No | — |  |
| `output_mode` | string | No | — | enum: `["locked_trace", "minimal_parametric", "reference_spline", "construction_reference"]` |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### create_revolved_body

Create and verify a separate revolved body from an explicit parametric sketch/axis with checkpoint and save. Use for profiles with arcs or splines; model.revolve covers polyline profiles, open or closed (rings, bushings).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch` | object | Yes | — | create_parametric_sketch args Nested definition: see complete JSON schema. |
| `revolve` | object | Yes | — | revolve_boss args Nested definition: see complete JSON schema. |
| `body_name` | string | Yes | — |  |
| `feature_name` | string | No | — |  |
| `checkpoint` | boolean | No | — |  |
| `save_path` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | — |  |
| `idempotency_key` | string | No | — |  |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### create_semantic_primitive

DEPRECATED: use create_revolved_body, create_swept_member, create_multibody_insert, shell, mirror_feature, linear_pattern, circular_pattern, create_parametric_sketch, execute_cad_plan. Generic dispatcher hides the argument contract of existing concrete tools. Compatibility calls remain available; describe for migration details.

**Migration:**

```json
{
  "deprecated": true,
  "catalog_since": "6.24.0",
  "callable": true,
  "replacements": [
    "create_revolved_body",
    "create_swept_member",
    "create_multibody_insert",
    "shell",
    "mirror_feature",
    "linear_pattern",
    "circular_pattern",
    "create_parametric_sketch",
    "execute_cad_plan"
  ],
  "reason": "Generic dispatcher hides the argument contract of existing concrete tools.",
  "migration": {
    "revolved_shell": "create_revolved_body",
    "tubular_member": "create_swept_member",
    "clearance_insert|clearance_pocket|cap_and_opening": "create_multibody_insert",
    "uniform_shell": "shell",
    "symmetric_pair": "mirror_feature",
    "linear_feature_array": "linear_pattern",
    "circular_feature_array": "circular_pattern",
    "hole_or_rib_array": "linear_pattern or circular_pattern; remove the dispatcher pattern argument",
    "capsule_profile": "create_parametric_sketch with two semicircles and two tangent lines; not a drop-in argument rename",
    "printable_hinge": "execute_cad_plan with the existing explicit operations/invariants and checkpoint+rollback transaction"
  }
}
```

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `kind` | string | Yes | — |  |
| `parameters` | object | Yes | — | Pattern parameters Nested definition: see complete JSON schema. |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### create_sketch

Create a new sketch on a standard plane (Front/Top/Right), including localized or renamed planes, with geometrically verified Normal To and Fit to Screen. Resolves native RefPlane features in tree order and selects the feature directly; selection diagnostics include the resolved name and method.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `plane` | string | No | `"Front"` | Plane to sketch on enum: `["Front", "Top", "Right"]` |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### create_sketch_on_face

Create a sketch on an existing body face, picked by a 3D point that must lie ON that face (user units, mm default). Applies verified Normal To and Fit to Screen.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `x` | number | No | `0` |  |
| `y` | number | No | `0` |  |
| `z` | number | No | `0` |  |
| `unit` | string | No | — | Unit (mm, inch, m) |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### create_swept_member

Create a checked sweep from a new/existing path and circular, elliptical or custom profile. Validates path and profile contact; uses a native circle sketch on SW2026. For ordinary round members use model.tube or model.variable_tube. In execute_python, sweep_checked(kind, path, diameter= | profile=) sweeps or cuts along a path sketch with the same native sweep and checks the result against the path (model_api_lookup python_build).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `path_sketch` | string | No | — |  |
| `path` | object | No | — | Optional create_parametric_sketch path args Nested definition: see complete JSON schema. |
| `profile` | object | Yes | — | circle/ellipse/custom profile Nested definition: see complete JSON schema. |
| `body_name` | string | Yes | — |  |
| `feature_name` | string | No | — |  |
| `merge` | boolean | No | — |  |
| `min_bend_radius` | number | No | — |  |
| `allow_sharp_corners` | boolean | No | — |  |
| `checkpoint` | boolean | No | — |  |
| `save_path` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | — |  |
| `idempotency_key` | string | No | — |  |
| `unit` | string | No | — |  |
| `auto_verify` | boolean | No | — |  |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### cut_extrude

DEPRECATED: use advanced_cut. Legacy cut lacks explicit multibody scope and guarded verification. Compatibility calls remain available; describe for migration details.

**Migration:**

```json
{
  "deprecated": true,
  "catalog_since": "6.24.0",
  "callable": true,
  "replacements": [
    "advanced_cut"
  ],
  "reason": "Legacy cut lacks explicit multibody scope and guarded verification.",
  "migration": "Use advanced_cut with explicit scope_bodies for multibody parts; describe its schema first."
}
```

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `depth` | number | No | `10` |  |
| `through_all` | boolean | No | `false` |  |
| `both_directions` | boolean | No | `false` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### delete_feature

Delete exactly one feature by name (delete_features with one name). Features that depend on it refuse the call (DELETE_CASCADE_REFUSED, listed) unless allow_cascade=true keeps them broken. delete_absorbed=true also removes its sketch (else it stays as a sketch of its own). A checkpoint is taken first.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — |  |
| `delete_absorbed` | boolean | No | `false` | Also delete absorbed sketches/features |
| `allow_cascade` | boolean | No | `false` | Delete even though dependents stay broken |
| `checkpoint` | boolean | No | `true` | Copy the part to a checkpoint first |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### delete_features

Delete exactly the named features of a part (and the sketches only they use), nothing else. Every feature that depends on them is listed first (would_break) and refuses the call (DELETE_CASCADE_REFUSED, nothing changed) unless allow_cascade=true, which keeps those dependents in the tree with errors; to delete them as well, name them. dry_run=true only reports. A checkpoint is taken first; if SolidWorks deletes anything else the part is restored from it (DELETE_UNEXPECTED_LOSS). The answer has the health of the tree and an undo call; the part is not saved.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `names` | array | Yes | — | Feature names to delete minItems: `1` maxItems: `200` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `dry_run` | boolean | No | `false` | Report the plan, change nothing |
| `allow_cascade` | boolean | No | `false` | Delete even though dependents stay broken |
| `delete_absorbed` | boolean | No | `true` | Also delete the sketches the features absorbed, unless another feature uses them |
| `checkpoint` | boolean | No | `true` | Copy the part to a checkpoint first (restore_checkpoint undoes) |
| `colour_rules` | string | No | `"changed"` | Kept colour rules afterwards: the bodies the deletion changed, every face, or none until save_document enum: `["changed", "all", "defer"]` |
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### draw_arc

Draw an arc by center and angles in the active sketch (sketch-local 2D coords) with verified Normal To / Fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `cx` | number | No | `0` |  |
| `cy` | number | No | `0` |  |
| `radius` | number | No | `25` |  |
| `start_angle` | number | No | `0` |  |
| `end_angle` | number | No | `90` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### draw_circle

Draw a circle in the active sketch (sketch-local 2D coords, user units) with verified Normal To / Fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `x` | number | No | `0` |  |
| `y` | number | No | `0` |  |
| `radius` | number | No | `25` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### draw_line

Draw in the active sketch using sketch-local 2D coordinates and user units. For model-space contours use sketch_contour. Automatically verifies Normal To and Fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `x1` | number | No | `0` |  |
| `y1` | number | No | `0` |  |
| `x2` | number | No | `100` |  |
| `y2` | number | No | `0` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### draw_polygon

Draw a regular polygon in the active sketch (sketch-local 2D coords) with verified Normal To / Fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `cx` | number | No | `0` |  |
| `cy` | number | No | `0` |  |
| `radius` | number | No | `25` |  |
| `sides` | integer | No | `6` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### draw_rectangle

Draw a rectangle in the active sketch (sketch-local 2D coords, user units) with verified Normal To / Fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `x1` | number | No | `-50` |  |
| `y1` | number | No | `-25` |  |
| `x2` | number | No | `50` |  |
| `y2` | number | No | `25` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### drive_mate

Move an assembly by one of its distance or angle mates (a closed chain too: SolidWorks solves it) to each of values and back. positions says how far every component went at each value; branch_jump and not_solved say where the mechanism does not follow. With views, cameras or directory the positions are photographed in one frame: a sheet and single files. keep=true leaves the assembly at the last value, unsaved. Whether anything touches on the way is asked of asm.check.motion(mate=, values=) or inspect_model(checks=...).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute path of the .SLDASM |
| `mate` | string | Yes | — | Name of the driving mate |
| `values` | array | Yes | — | Values to stop at: degrees or mm, inside the range of the mate minItems: `1` maxItems: `24` Nested definition: see complete JSON schema. |
| `step` | number | No | — | Between two solved positions (default 2) exclusiveMinimum: `0` |
| `views` | array | No | — | maxItems: `6` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `cameras` | array | No | — | Cameras as in observe_model: {name, direction, up} maxItems: `6` Nested definition: see complete JSON schema. |
| `directory` | string | No | — | Absolute folder of the pictures (default observations beside the assembly) |
| `width` | integer | No | `900` | minimum: `256` maximum: `2000` |
| `display` | string | No | `"current"` | enum: `["current", "shaded", "shaded_edges"]` |
| `hide` | array | No | — | Components left out of the pictures Nested definition: see complete JSON schema. |
| `keep` | boolean | No | `false` | Stay at the last value |
| `expected_revision` | string | No | — | Default: the revision it has now |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |

### execute_cad_plan

Run a bounded expert operation plan with $steps.N result references and predefined conditions. Use execute_model_code for ordinary shape composition.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `plan_id` | string | Yes | — |  |
| `operations` | array | Yes | — | Plan steps Nested definition: see complete JSON schema. |
| `transaction` | object | No | — | Checkpoint/rollback policy Nested definition: see complete JSON schema. |
| `invariants` | object | No | — | Plan invariants Nested definition: see complete JSON schema. |
| `unit` | string | No | — |  |
| `budget` | object | No | — | Plan budget Nested definition: see complete JSON schema. |
| `save_path` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` |  |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### execute_python

Run Python on the shared STA with sw, doc, automation and typed COM helpers; print returns output. It runs on the document_path part (activated first) or the ACTIVE one; the answer names it. Raw API units are metres, the helpers work in mm: model_api_lookup("python") lists them, their failure answers and the COM traps; a failure carries details.call_hint and details.script_location. code, or script_path: a .py file run under its own name; args reaches it as ARGS; namespace="session" keeps global names for the next call on the same part; files given to register_helpers run first. progress(done, total, label) and the last printed lines show in RUNNING answers. checkpoint=true copies the part first. The answer holds the stdout (print summaries, not bulk data) and result as str(result) (json.dumps it); changes and feature_health when the tree changed, after a failure too while SolidWorks answers (post_state). A long run answers RUNNING: collect it with wait_operation; a timeout never cancels COM.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `code` | string | No | — |  |
| `script_path` | string | No | — | Absolute path of a .py file to run instead of code |
| `args` | object | No | — | Values the script reads as the dictionary ARGS |
| `namespace` | string | No | `"fresh"` | session keeps the script's global names for the next call while the same document is active enum: `["fresh", "session"]` |
| `command_in_progress` | boolean | No | `true` | Run the script inside ISldWorks.CommandInProgress, as builds run: a COM call of a large part costs about 0.3 ms instead of 4; false runs it outside, as before 6.44.0rc6 |
| `checkpoint` | boolean | No | `false` | Copy the active saved part to a checkpoint before the script runs; a failed script names restore_checkpoint with its id in recommended_actions |
| `helpers` | array | No | — | Absolute .py files run before the script in this call only, after the registered helpers maxItems: `16` Nested definition: see complete JSON schema. |
| `document_path` | string | No | — | Part to run the script on: activated (opened silently when closed) and checked first. Default: the active document |
| `colour_rules` | string | No | — | Kept colour rules after a change: changed (default) paints the bodies the script touched, all every face, defer none until save_document enum: `["changed", "all", "defer"]` |
| `post` | array | No | — | Checks after the script (default the first three; [] for a reading script): changes, feature health, kept colour rules; revision (asked for only) adds data.revision uniqueItems: `true` Nested definition: see complete JSON schema. |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### execute_python_async

DEPRECATED: use execute_python, wait_operation. Every call now answers RUNNING after the synchronous wait, so a separate asynchronous entry is redundant. Compatibility calls remain available; describe for migration details.

**Migration:**

```json
{
  "deprecated": true,
  "catalog_since": "6.29.4",
  "callable": true,
  "replacements": [
    "execute_python",
    "wait_operation"
  ],
  "reason": "Every call now answers RUNNING after the synchronous wait, so a separate asynchronous entry is redundant.",
  "migration": "Call execute_python with the same code; when it answers status RUNNING collect the result with wait_operation(operation_id)."
}
```

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `code` | string | Yes | — |  |
| `checkpoint` | boolean | No | `false` | Copy the active saved part to a checkpoint before the script runs; a failed script names restore_checkpoint with its id in recommended_actions |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### export_bundle

Export selected bodies to explicit SLDPRT/STEP/STL destinations with rebuild, structural checks, hashes and atomic rollback. Supports expert destination/overwrite workflows; export_model is the stricter new-directory shape delivery route.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sldprt_path` | string | Yes | — |  |
| `step_path` | string | Yes | — |  |
| `stl_directory` | string | Yes | — |  |
| `bodies` | array | No | — | Nested definition: see complete JSON schema. |
| `naming` | object | No | — | Body-to-filename mapping Nested definition: see complete JSON schema. |
| `stl` | object | No | — | STL quality, deviation_mm, angle_tolerance_deg, binary, and preserve_origin settings Nested definition: see complete JSON schema. |
| `report` | boolean | No | — |  |
| `overwrite` | boolean | No | — |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### export_file

Export the active document, or the document of document_path, by extension: STEP, STL, IGES, Parasolid (x_t, x_b), 3MF, SAT, WRL, PLY and others; the answer names the document exported. A shape model is delivered with export_model (checked SLDPRT, STEP, STL).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `filepath` | string | Yes | — | Output path; extension selects format |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document to export; the server opens or activates it first and gives the active document back afterwards. Omitted: the active document |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### export_print_set

Keep one folder of print files for a set of parts: an STL per printed object, turned onto its print face (up, or model.print_settings, or the best face), standing on the table, checked (closed, as large as its solid; contact, overhang, size of the table). items names parts or single bodies, assembly takes all its parts (parts, exclude) with their number. print_set.json says of every file which part, revision and shape it is. A repeated call writes what changed since, moves the old versions to retire and never touches files it did not write. dry_run=true tells what changed since the last call. frame="part" keeps the coordinates of the part. Which version lies in a slicer project: identify_print.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `directory` | string | Yes | — | Absolute path of the folder; made when missing |
| `items` | array | No | — | minItems: `1` maxItems: `400` Nested definition: see complete JSON schema. |
| `assembly` | string | No | — | Absolute .SLDASM path instead of items |
| `parts` | array | No | — | Only these parts of the assembly (file, component or name in its program) minItems: `1` Nested definition: see complete JSON schema. |
| `exclude` | array | No | — | Parts of the assembly to leave out Nested definition: see complete JSON schema. |
| `frame` | string | No | `"print"` | enum: `["print", "part"]` |
| `table` | array | No | — | [x, y, height] of the printer in mm (default: the one Bambu Studio has chosen) minItems: `2` maxItems: `3` Nested definition: see complete JSON schema. |
| `deviation_mm` | number | No | `0.02` | minimum: `0.001` maximum: `0.5` |
| `retire` | string | No | `"Obsolete"` | Subfolder of the replaced versions |
| `retire_others` | boolean | No | `false` | Files of earlier calls this call does not name go there too |
| `adopt` | boolean | No | `false` | STL of other programs under the names of this call go there instead of a refusal |
| `skip_failed` | boolean | No | `false` | Write the good files when the mesh of another fails its checks |
| `dry_run` | boolean | No | `false` |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### export_sketch_geometry

Export true CAD primitives, stable IDs, transforms, topology, relations and compact summary; full geometry goes to a file unless inline mode is explicitly requested.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | Yes | — |  |
| `coordinate_system` | string | No | — |  |
| `unit` | string | No | — |  |
| `include` | object | No | — | construction/relations/dimensions/topology Nested definition: see complete JSON schema. |
| `output` | object | No | — | summary_and_file/compact/inline output Nested definition: see complete JSON schema. |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### extrude_sketch

DEPRECATED: use advanced_extrude. Legacy extrusion lacks the guarded feature verification of advanced_extrude. Compatibility calls remain available; describe for migration details.

**Migration:**

```json
{
  "deprecated": true,
  "catalog_since": "6.24.0",
  "callable": true,
  "replacements": [
    "advanced_extrude"
  ],
  "reason": "Legacy extrusion lacks the guarded feature verification of advanced_extrude.",
  "migration": "Map the legacy Blind/MidPlane arguments to advanced_extrude; describe its schema first."
}
```

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `depth` | number | No | `10` |  |
| `both_directions` | boolean | No | `false` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### feature_health

Health of the feature tree of the active (or named) part in one call: every feature with an error or a warning (the What's Wrong list: code and code_name) and the solid bodies; a deleted parent shows in its dependents at once, before any rebuild. About 0.1 s on 860 features. healthy: no errors, missing references or warnings this server has not reported before (new_warnings; the first report counts all), while warning_count counts all. bodies=true adds the kernel check of every solid body (kernel_faults). On request: end_refs reads the end-condition references of extrudes "up to body/surface/vertex" (slow: a rollback each, limited by end_refs_limit), sketch_relations counts dangling sketch relations (12 s on 860 features), rebuild=true runs ForceRebuild3 first. No feature changes; after rebuild or end_refs SolidWorks marks the part as changed (document_dirty in the answer).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `scope` | object | No | — | One of {"after": "&lt;feature&gt;"} (the features below it) or {"names": ["&lt;feature&gt;", ...]}; omitted: the whole tree Nested definition: see complete JSON schema. |
| `rebuild` | boolean | No | `false` | ForceRebuild3 before reading (What's Wrong dialogs stay closed) |
| `bodies` | boolean | No | `false` | IBody2.Check3 of every solid body: kernel_faults [{body, count, codes}] |
| `parts` | boolean | No | `false` | Assembly: errors, bodies, faces and volume of every part file in one answer; with rebuild=true each part is rebuilt first and what changed is named |
| `end_refs` | boolean | No | `false` | Check the references of extrudes up to a body, surface or vertex: each rolls back and rebuilds (10 s per extrude on an 860-feature part) |
| `end_refs_limit` | integer | No | `8` | At most this many extrudes are read, the last of the scope first; the rest are listed in end_refs_not_checked minimum: `1` maximum: `1000` |
| `sketch_relations` | boolean | No | `false` | Count dangling relations of every sketch |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### fillet_edges

Constant-radius fillet. Edges are picked by rays (edge_rays, hit only VISIBLE bodies) or must be pre-selected. Radius in user units (mm default). Auto-verifies (GetFaces) and deletes dead features. In a shape program use model.fillet: it belongs to the program and survives edits.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `radius` | number | No | `2` |  |
| `edge_rays` | array | No | — | Rays selecting edges: [{'origin':[x,y,z],'direction':[dx,dy,dz]}] Nested definition: see complete JSON schema. |
| `feature_name` | string | No | — |  |
| `auto_verify` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### fix_freeze_bar

Disable the Freeze Bar and move it to the tree top. Automatic on connect and supported feature operations; use manually only to recover frozen features.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### get_capabilities

Inspect installed interfaces, operations, backends, export formats and limits when diagnosing an unsupported operation. Reports optional vectorization weights, missing files, model paths and CUDA readiness. Ordinary modeling starts with get_model_context.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### get_document_info

Read the title, type, path and feature/body counts of the active document (or of document_path). Use get_model_context for shape-program parameters and revision.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the document to describe; the server opens or activates it first and gives the active document back afterwards. Omitted: the active document |

### get_environment_status

Diagnostics: connection, active doc, typed makepy module availability, freeze-bar state, modal dialog.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### get_feature_status

Read feature type, suppression and owned face count. Zero faces alone does not prove failure for reference geometry, transforms or consumed upstream features.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### get_job_result

DEPRECATED: use wait_operation. Alias kept from before every long call answered RUNNING. Compatibility calls remain available; describe for migration details.

**Migration:**

```json
{
  "deprecated": true,
  "catalog_since": "6.29.4",
  "callable": true,
  "replacements": [
    "wait_operation"
  ],
  "reason": "Alias kept from before every long call answered RUNNING.",
  "migration": "wait_operation(operation_id=<job_id>, wait_sec=<timeout>) returns the same result."
}
```

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `job_id` | string | Yes | — |  |
| `timeout` | number | No | `0` | Seconds to block waiting (0 = return immediately) |

### get_session_metrics

Read runtime counters of the expert transaction layer: rebuild/rollback counts, per-tool timings and the progress of the active operation. To review a modeling run (calls, answer sizes, slowest operations) use get_session_report.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### get_session_report

COM-free counters of this MCP session from its local call trace: calls and seconds by tool, mutations and how many answered RUNNING, recovery calls, errors by code, answer and input sizes, slowest operations. Program text is never stored. Use it to review a modeling run.

No named inputs in the schema.

### get_sketch_status

Diagnostic: active sketch state, sketch count, sketch names.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### get_solidworks_info

Get SolidWorks installation information.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### group_features

Put features of a part into a feature tree folder (made when missing). Features that follow one another are grouped where they are; others are moved in, keeping their order (SolidWorks refuses a move before a feature they depend on: not_moved). A sketch absorbed by a feature goes with it. The geometry must stay: a move that changes a body is undone from the checkpoint (GEOMETRY_CHANGED). The answer lists the members; not saved.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `names` | array | Yes | — | Feature names minItems: `1` maxItems: `200` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `folder` | string | Yes | — | Name of the folder minLength: `1` |
| `checkpoint` | boolean | No | `true` | Copy the part to a checkpoint first (restore_checkpoint undoes) |
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### hide_body

Hide a body by name.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### history

The kept states of a part or an assembly made by a program, with dates: the last three edits and the pinned ones. pin="before RC" keeps the saved state under that label for good (an assembly with the parts its program builds); state=&lt;id&gt; pins an older one, unpin=&lt;label&gt; lets it go. execute_model_code(mode="revert", to=&lt;label or id&gt;) puts a state back and leaves it kept; what was there goes into the history. Works without SolidWorks.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute path of the .SLDPRT or .SLDASM |
| `pin` | string | No | — | Label to keep the state under minLength: `1` maxLength: `80` |
| `state` | string | No | — | With pin: the id of the kept state to pin (default: the saved document) |
| `unpin` | string | No | — | Label of a pinned state to delete |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### identify_print

Which parts, and which versions of them, lie in a slicer project, a 3MF or an STL, without SolidWorks: every mesh is compared by volume, surface and moments with the versions export_print_set wrote down (print_set.json, old ones too) and with the STL files in directories (default: the folder of the file, for an old version in Obsolete its print set). state: current, retired (with its date), file (an STL of no print set) or unknown with nearest and differs_by; a mirrored part is told from its twin. For a project print_sets names the parts of the set that are not in it and the counts that differ.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `file` | string | Yes | — | Absolute path of the .3mf or .stl |
| `directories` | array | No | — | Absolute folders to look in, with three levels of subfolders minItems: `1` maxItems: `12` Nested definition: see complete JSON schema. |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### image_to_sketch

Convert raster line art or silhouettes into validated native sketch geometry. Use for an actual tracing task; choose trace/output modes and calibration explicitly. Deep backends require optional model weights; MODEL_WEIGHTS_MISSING or MODEL_WEIGHTS_INVALID explains how to install or repair them. Ordinary CAD remains available without weights. Analysis is isolated; CAD commit is transactional. Ordinary 3D references do not require tracing.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `image_path` | string | Yes | — |  |
| `sketch_name` | string | Yes | — |  |
| `plane` | string | No | — | enum: `["Front", "Top", "Right"]` |
| `unit` | string | No | — |  |
| `image_mode` | string | No | — | enum: `["filled_silhouette", "technical_drawing", "line_drawing", "trace_as_is"]` |
| `contour_selection` | object | No | — | ROI/topology selection Nested definition: see complete JSON schema. |
| `trace` | object | No | — | Explicit boundary selection policy Nested definition: see complete JSON schema. |
| `calibration` | object | Yes | — | bbox/two-point/mm-per-pixel calibration Nested definition: see complete JSON schema. |
| `placement` | object | No | — | Named image anchor and model placement Nested definition: see complete JSON schema. |
| `geometry` | object | No | — | Legacy alias for approximation controls Nested definition: see complete JSON schema. |
| `approximation` | object | No | — | Primitive fitting controls Nested definition: see complete JSON schema. |
| `validation` | object | No | — | IoU/Hausdorff/topology gates Nested definition: see complete JSON schema. |
| `commit` | object | No | — | Confidence/checkpoint/rollback policy Nested definition: see complete JSON schema. |
| `debug` | object | No | — | Overlay/vector artifact policy Nested definition: see complete JSON schema. |
| `models` | object | No | — | Optional local SAM/ViTMatte model IDs Nested definition: see complete JSON schema. |
| `require_orthographic` | boolean | No | `false` | Reject implicit perspective tracing unless projection.mode is orthographic or homography |
| `projection` | object | No | — | Explicit orthographic/perspective policy Nested definition: see complete JSON schema. |
| `idempotency_key` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### import_file

Open a STEP, IGES or Parasolid file as a new part and diagnose it: every solid body with volume, faces and kernel faults (IBody2.Check3), sheet bodies, the features the import made, and the repair of a faulty body (delete_face with a patch). A STEP holding an assembly comes in as that assembly with its components. 3D Interconnect is off unless interconnect=true; system options are restored; a modal dialog left open is closed and named (dialogs_closed). A mesh (.stl, .3mf, .obj, .ply) is cleaned first (vertices welded, degenerate and repeated facets dropped, normals from the winding: cleaning) and imported as a graphics body (default), a surface or a solid (closed, up to 40000 facets, checked too); with save_as the cleaned mesh is kept beside the part (&lt;part&gt;.mesh.stl) and assembly checks measure the part by it. save_as saves the part (.SLDPRT) or the assembly and its parts beside it (.SLDASM) in a folder made for it. A failure after the file opened names what stays open (IMPORT_FAILED, SAVE_FAILED, document).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `path` | string | Yes | — | Absolute path of an existing STEP, IGES, Parasolid, STL, 3MF, OBJ or PLY file |
| `interconnect` | boolean | No | `false` | Keep the part linked to the file (3D Interconnect, MBimport feature) |
| `body` | string | No | — | A mesh: the body it becomes (default graphics) enum: `["graphics", "surface", "solid"]` |
| `units` | string | No | — | A mesh: the unit of its coordinates (default mm) enum: `["mm", "cm", "m", "inch"]` |
| `save_as` | string | No | — | New absolute .SLDPRT path to save the imported part (.SLDASM for a STEP that holds an assembly: its parts are saved beside it) |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### linear_pattern

Linear pattern of feature(s) along a direction (edge/axis by ray or name). spacing in user units. NOTE: patterning a lone base body (no cuts/bosses) does not materialize on SW2026 - pattern the cut/boss feature instead. Auto-verifies. In a shape program use model.pattern(count=, step=).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `seed_features` | array | Yes | — | Nested definition: see complete JSON schema. |
| `direction_edge_ray` | object | No | — |  |
| `direction_entity` | string | No | — | Edge/axis/plane name for direction 1 |
| `count` | integer | No | `3` |  |
| `spacing` | number | No | `20` |  |
| `reverse` | boolean | No | `false` |  |
| `count2` | integer | No | `1` |  |
| `spacing2` | number | No | `20` |  |
| `direction2_edge_ray` | object | No | — |  |
| `direction2_entity` | string | No | — |  |
| `reverse2` | boolean | No | `false` |  |
| `feature_name` | string | No | — |  |
| `auto_verify` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### list_bodies

List solid bodies: name, visibility, bbox, face count.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `include_hidden` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### list_checkpoints

Checkpoints of a part, newest first: id, label, time, size, feature and body counts, and whether unsaved changes were included.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | No | — | Absolute path of the part. Default: the active document |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### list_colour_rules

The colour rules a part keeps (set_face_colors keep=true), in the order they are applied.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | No | — | Absolute path of the part. Default: the active document |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### list_external_references

External references of the active (or named) part: model, feature, status (broken, locked, in_context, out_of_context, dangling). A part with references that are not broken opens with the dialog "Open External Referenced documents" unless it is opened silently.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | No | — | Absolute path of the part. Default: the active document |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### list_features

List all features in the model.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### list_jobs

DEPRECATED: use get_executor_status, get_session_report. Lists only the jobs of execute_python_async. Compatibility calls remain available; describe for migration details.

**Migration:**

```json
{
  "deprecated": true,
  "catalog_since": "6.29.4",
  "callable": true,
  "replacements": [
    "get_executor_status",
    "get_session_report"
  ],
  "reason": "Lists only the jobs of execute_python_async.",
  "migration": "get_executor_status(operation_id=...) reports one operation; get_session_report summarises the session."
}
```

No named inputs in the schema.

### list_open_documents

List all open documents.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### mesh_geometry

Exact numbers for a shape program from a CAD part that came as triangles (.stl, .3mf, .obj, .glb), without SolidWorks. cad_faces: planes with their true outline of lines and arcs, cylinders, cones, spheres and tori with axis and radius, the largest first; faces=[numbers] gives whole outlines. sketch: a section as closed loops, also of a mesh with a missing face. Segments go into model.outline as they are. stations: sections along axis at the offsets at with equal numbers of points for model.curve and loft_surface. features: holes (through or blind, steps), pins, pockets, bosses. mate_search: at and rotate of asm.part that put the pins of documents[0] into the holes of documents[1]. overlap: the overlap or gap of every pair of documents. save_path keeps all numbers as .json, or as .py constants.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `mode` | string | Yes | — | enum: `["cad_faces", "sketch", "stations", "features", "mate_search", "overlap"]` |
| `reference_mesh` | string | No | — | Absolute path of the mesh |
| `transform` | object | No | — | Mesh to model mm (Y up): matrix (4x4 rows) or translate, rotate_deg [x,y,z] (extrinsic X, Y, Z), scale (mm per unit); a Z-up mesh facing -Y: rotate_deg [-90,0,0] Nested definition: see complete JSON schema. |
| `documents` | array | No | — | Instead of reference_mesh: meshes and drafts of built parts, placed minItems: `1` maxItems: `32` Nested definition: see complete JSON schema. |
| `zone` | array | No | — | [[min x, y, z], [max x, y, z]]: only the triangles that reach into it minItems: `2` maxItems: `2` Nested definition: see complete JSON schema. |
| `plane` | object | No | — | sketch: {plane: 'Front' \| 'Top' \| 'Right', offset} or {origin, normal, x_dir}; the segments are in its coordinates Nested definition: see complete JSON schema. |
| `axis` | string | No | `"Z"` | stations: square to it enum: `["X", "Y", "Z"]` |
| `at` | array | No | — | stations: offsets along axis, mm minItems: `1` maxItems: `200` Nested definition: see complete JSON schema. |
| `points` | integer | No | `24` | stations minimum: `3` maximum: `512` |
| `near` | array | No | — | stations: which of several curves (default the longest) minItems: `3` maxItems: `3` Nested definition: see complete JSON schema. |
| `types` | array | No | — | cad_faces: only these Nested definition: see complete JSON schema. |
| `faces` | array | No | — | cad_faces: these numbers of the first answer, with all segments minItems: `1` maxItems: `60` Nested definition: see complete JSON schema. |
| `limit` | integer | No | `40` | minimum: `1` maximum: `500` |
| `min_area_mm2` | number | No | `1` | minimum: `0` |
| `tolerance_mm` | number | No | — | How far corners lie beside one surface or curve (default 0.003) exclusiveMinimum: `0` |
| `max_clearance_mm` | number | No | `1` | mate_search: hole over pin minimum: `0` |
| `save_path` | string | No | — | Absolute .json or .py |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### mirror_feature

Mirror feature(s) or bodies about a plane/planar face (mirror_plane name or mirror_face_ray). Provide seed_features OR mirror_bodies. In a shape program use model.mirror.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `mirror_plane` | string | No | — | Mirror plane/face name, e.g. 'Right Plane' |
| `mirror_face_ray` | object | No | — |  |
| `seed_features` | array | No | — | Nested definition: see complete JSON schema. |
| `mirror_bodies` | array | No | — | Nested definition: see complete JSON schema. |
| `merge` | boolean | No | `true` |  |
| `feature_name` | string | No | — |  |
| `auto_verify` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### normal_to_sketch

Orient an active 2D sketch face-on, preserve the nearest stable side/up, then verify axes and pixel framing. Automatic for supported sketch tools; no extra call needed after them.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `zoom_to_fit` | boolean | No | `true` |  |
| `angular_tolerance_deg` | number | No | `0.1` | minimum: `0.001` maximum: `5.0` |
| `prefer_native` | boolean | No | `true` |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### open_document

Open an existing SolidWorks document, silently by default: a part with external references opens without the "Open External Referenced documents" dialog. Shape tools that take document_path open or activate that part themselves (silently too).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `filepath` | string | Yes | — | Path to file |
| `external_references` | string | No | `"skip"` | skip: referenced documents stay closed (no dialog); load: they are loaded in memory (no dialog); ask: the SolidWorks dialogs as before enum: `["skip", "load", "ask"]` |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### overlay_model

The visible edges of parts and assemblies drawn over a photograph through a camera of solve_camera, one colour per component, without SolidWorks (from the drafts of their programs or meshes). Shows at once whether a part is where the photo has it. not_in_picture names what the camera does not see.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `image` | string | Yes | — | Absolute path of the photo the camera was solved for |
| `documents` | array | Yes | — | minItems: `1` maxItems: `64` Nested definition: see complete JSON schema. |
| `camera` | object | No | — | The camera solve_camera answered with, or a picture of observe_model with its mapping |
| `camera_path` | string | No | — | Instead of camera: the .json solve_camera saved |
| `fill` | number | No | `0.18` | How strongly the faces are tinted; 0 draws the edges alone minimum: `0` maximum: `1` |
| `width` | integer | No | `1600` | minimum: `256` maximum: `4000` |
| `directory` | string | No | — | Absolute folder of the picture |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### pack_and_go

Copy an assembly, a part or a drawing with everything it refers to into a new folder (Pack and Go), the folders below root kept. The records of this server go along with their paths turned to the copy, so the copy can be edited by its programs. references says whether the copies refer to files of the new folder only; that cannot be read while documents of the same names are open (not_checked).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute path of the .SLDASM, .SLDPRT or .SLDDRW |
| `directory` | string | Yes | — | Absolute path of a new or empty folder |
| `keep_folders` | boolean | No | `true` | false: all files in one folder |
| `root` | string | No | — | Folder whose structure is kept (default: the common one) |
| `drawings` | boolean | No | `false` | Drawings of these parts too |
| `also` | array | No | — | Files and folders below root to copy as they are, such as Programs Nested definition: see complete JSON schema. |
| `dry_run` | boolean | No | `false` |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### photo_to_model

Pixels of a photograph in model coordinates, without SolidWorks: the line of sight of each pixel meets plane {origin, normal} (with x_dir also on_plane [x, y], ready for model.outline on that plane), or the first surface of documents (component, point and normal). For a sketch drawn on a photo: where its corners lie on the model. Needs the camera of solve_camera.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `px` | array | Yes | — | Pixels [u, v] of the photo minItems: `1` maxItems: `2000` Nested definition: see complete JSON schema. |
| `camera` | object | No | — | The camera solve_camera answered with, or a picture of observe_model with its mapping |
| `camera_path` | string | No | — | Instead of camera: the .json solve_camera saved |
| `plane` | object | No | — | Nested definition: see complete JSON schema. |
| `documents` | array | No | — | minItems: `1` maxItems: `64` Nested definition: see complete JSON schema. |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### present_model

Turntable presentation for screen recording: frames the model so it fills the viewport during the whole turn, gives it a 3D look (camera slightly above, SolidWorks perspective) and turns it about its vertical axis in small even steps. action=prepare shows the first frame only; start (default) frames and turns, reusing a prepared frame when nothing moved, so the recording does not jump; stop answers at once, also while a turn runs, and ends it after the current frame, as does Esc pressed in SolidWorks; restore returns the view saved before the first presentation of the document. The speed is step_deg per delay_ms: the default 0.5 degrees every 33 ms (30 frames per second, the rate of screen recorders) turns once in about 24 s. A turn longer than the call answers RUNNING: collect it with wait_operation; other CAD calls wait meanwhile (QUEUED). Only the view changes: geometry, display mode and the file stay as they are; planes and sketches stay hidden until restore.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `action` | string | No | `"start"` | enum: `["start", "prepare", "stop", "restore"]` |
| `document_path` | string | No | — | Saved part or assembly to present; it is activated or opened first. Default: the active document |
| `degrees` | number | No | `360` | Total turn; 720 turns twice maximum: `3600` exclusiveMinimum: `0` |
| `step_deg` | number | No | `0.5` | Angle per frame minimum: `0.05` maximum: `10` |
| `delay_ms` | number | No | `33` | Time from one frame to the next, drawing included (a frame usually takes 10-25 ms to draw). A slower frame is followed at once with the same step, so the turn takes longer; 0 draws as fast as SolidWorks can minimum: `0` maximum: `1000` |
| `direction` | string | No | `"clockwise"` | Turn of the model seen from above; clockwise moves its front to the left of the screen enum: `["clockwise", "counterclockwise"]` |
| `start_yaw_deg` | number | No | `25` | Camera azimuth of the first frame: 0 is the front view (from +Z when Y is up, from -Y when Z is up), 90 looks from +X minimum: `-3600` maximum: `3600` |
| `elevation_deg` | number | No | `12` | Camera height above the horizontal plane of the model; negative looks from below minimum: `-60` maximum: `60` |
| `perspective` | boolean | No | `true` | SolidWorks perspective view; false keeps it orthographic |
| `perspective_distance` | number | No | `3` | Observer distance in object sizes as in SolidWorks View &gt; Display &gt; Perspective (3 is its default; larger is flatter) minimum: `1` maximum: `50` |
| `fill` | number | No | `0.9` | Largest share of the viewport width or height the bounding boxes of the bodies take at any moment of the turn minimum: `0.3` maximum: `0.98` |
| `up_axis` | string | No | `"y"` | Vertical axis of the model: y (this server's convention) or z (Z-up imports) enum: `["y", "z"]` |
| `pivot` | string | No | `"center"` | Turn axis through the centre of the visible bodies or through the model origin enum: `["center", "origin"]` |
| `pivot_mm` | array | No | — | A point of the turn axis [x, y, z] in model mm instead of pivot, e.g. the axis of a main body when parts stick out to one side; its height along the axis is ignored minItems: `3` maxItems: `3` Nested definition: see complete JSON schema. |
| `hold_before_sec` | number | No | `2` | Still first frame before the turn minimum: `0` maximum: `30` |
| `hold_after_sec` | number | No | `2` | Still last frame after the turn minimum: `0` maximum: `30` |
| `hide_helpers` | boolean | No | `true` | Hide planes, sketches, axes and origins; restore shows them again |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### print_check

What a printer needs to know of a built part, of a draft before it is built (source="draft", code or code_path) or of an .stl/.3mf (mesh_path). thickness: walls thinner than min_mm (1.2) with place, area and component, in zone and bodies; two faces that run together to an edge are marked wedge_deg. narrow_slots: gaps narrower than min_mm (0.4), which a slicer closes. row: along path {from, to}, a line on the surface (mid makes it an arc), every stretch deeper than depth_mm with its length and the gap to the next. printability: support, walls, slots and overhangs with the options of inspect_model.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `mode` | string | Yes | — | enum: `["thickness", "narrow_slots", "row", "printability"]` |
| `document_path` | string | No | — | Absolute path of the part |
| `source` | string | No | — | native: the built part (default with document_path); draft: its program enum: `["native", "draft"]` |
| `code` | string | No | — | maxLength: `150000` |
| `code_path` | string | No | — |  |
| `parameters` | object | No | — |  |
| `mesh_path` | string | No | — |  |
| `units` | string | No | `"mm"` | enum: `["mm", "cm", "m", "inch"]` |
| `bodies` | array | No | — | minItems: `1` Nested definition: see complete JSON schema. |
| `zone` | array | No | — | [[min x, y, z], [max x, y, z]] minItems: `2` maxItems: `2` Nested definition: see complete JSON schema. |
| `min_mm` | number | No | — | maximum: `50` exclusiveMinimum: `0` |
| `path` | object | No | — | Nested definition: see complete JSON schema. |
| `depth_mm` | number | No | `0.2` | maximum: `100` exclusiveMinimum: `0` |
| `printability` | object | No | — | The options of inspect_model(printability) |
| `expected_revision` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### probe_ray

Return the first hit point and entity/body along a ray. Hits visible bodies only; hide occluders when needed. Coordinates and tolerance use user units.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `origin` | array | Yes | — | [x,y,z] ray origin Nested definition: see complete JSON schema. |
| `direction` | array | Yes | — | [dx,dy,dz] ray direction Nested definition: see complete JSON schema. |
| `sel_type` | string | No | `"face"` | enum: `["face", "edge", "vertex", "body"]` |
| `radius` | number | No | `0.01` | Ray radius / tolerance (user units) |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### probe_rays

Batch first-hit ray queries on visible bodies. Use for a specific location or section question; coordinates use user units. Faces and bodies go through one native RayIntersections call per 1000 rays (visible solid bodies) and each hit carries normal and a stable face_id; edges and vertices are probed ray by ray. For thousands of rays or a relief grid use ray_cast and height_map in execute_python.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `rays` | array | Yes | — | List of {'origin':[x,y,z],'direction':[dx,dy,dz]} Nested definition: see complete JSON schema. |
| `sel_type` | string | No | `"face"` | enum: `["face", "edge", "vertex", "body"]` |
| `radius` | number | No | `0.01` |  |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### probe_section

Sample visible bodies with a radial ray fan in axis=value (x/y/z). Returns the first hit per ray; theta=0 is +X for z, +Y for x, +Z for y. For body-scoped shape sections use inspect_model.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `axis` | string | No | `"z"` | Section plane normal enum: `["x", "y", "z"]` |
| `value` | number | No | `0` | Plane coordinate along axis (user units) |
| `origin` | array | No | — | Fan centre [x,y,z] (axis component overridden by value). Default [0,0,0] Nested definition: see complete JSON schema. |
| `n_rays` | integer | No | `36` |  |
| `angle_start` | number | No | `0` |  |
| `angle_end` | number | No | `360` |  |
| `sel_type` | string | No | `"face"` | enum: `["face", "edge", "vertex", "body"]` |
| `radius` | number | No | `0.01` |  |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### rebuild_references

Rebuild and save the documents that use a changed part or assembly: mirrored and derived parts, assemblies and drawings under directory (default: its folder with the subfolders), found without opening them. A document open with unsaved changes is skipped; closed ones are opened and closed again. dry_run=true only lists them.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute path of the changed document |
| `directory` | string | No | — | Absolute folder to search |
| `dry_run` | boolean | No | `false` |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### recover_environment

Apply a bounded recovery policy: inspect UI, clear selection, exit sketch, repair Freeze Bar and at most one explicitly requested retry. Refuses while a dialog is open, except What's Wrong (the rebuild error list): it clicks its Close button, as every call does when What's Wrong is the only window in the way, and returns the feature errors it listed (feature_health); dialog_policy={"rebuild_error": "close"} closes it also with SOLIDWORKS_MCP_REBUILD_DIALOGS=1. Any other dialog is answered by a person in SolidWorks. Does not resolve an unknown COM outcome.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `retry_operation` | object | No | — | Optional {op,args} retry Nested definition: see complete JSON schema. |
| `max_retries` | integer | No | — | minimum: `0` maximum: `1` |
| `dialog_policy` | object | No | — | Only {"rebuild_error": "close"}: close What's Wrong even when automatic closing is off Nested definition: see complete JSON schema. |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### reference_axis

Create a reference axis (InsertAxis2) from defining entities such as two planes.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `entity_names` | array | Yes | — | Entities 'name:type' (type PLANE/FACE/EDGE/VERTEX), e.g. ['Front Plane:PLANE','Right Plane:PLANE'] Nested definition: see complete JSON schema. |
| `feature_name` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### reference_plane

Create a reference plane offset from a plane or planar face (source by name, or source_ray to pick a face). offset in user units (mm default).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `source` | string | No | — | Source plane/face name, e.g. 'Front Plane' |
| `source_ray` | object | No | — | Ray to pick a planar face |
| `offset` | number | No | `10` |  |
| `reverse` | boolean | No | `false` |  |
| `feature_name` | string | No | — |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### register_helpers

Register helper Python files that every execute_python runs first, in the namespace of the script, like exec of the file. Each is compiled once and again only when the file changes, and tracebacks name its lines. The list belongs to the server process: every session of it runs the same helpers (script.helpers in an answer names them), and it is gone after a server restart. replace=false adds to the list, clear=true (or paths=[]) empties it. COM-free.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `paths` | array | No | — | Absolute .py paths, run in this order; required unless clear=true maxItems: `16` Nested definition: see complete JSON schema. |
| `replace` | boolean | No | `true` | false adds to the registered files |
| `clear` | boolean | No | `false` | Empty the list (some MCP clients drop an empty paths list) |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### rename_body

Rename a solid body.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `old_name` | string | Yes | — |  |
| `new_name` | string | Yes | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### rename_feature

Rename a feature. Reads back the ACTUAL resulting name (SolidWorks silently keeps the old name on collision); on collision an auto-suffixed name (_2) is applied and reported with a warning.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `old_name` | string | Yes | — |  |
| `new_name` | string | Yes | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### render_sketch_svg

Render one or more exported sketches to layered, parse-verified SVG while preserving line/circle/arc/spline entity identities.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_names` | array | Yes | — | Nested definition: see complete JSON schema. |
| `path` | string | Yes | — |  |
| `view` | object | No | — | viewBox/unit/padding Nested definition: see complete JSON schema. |
| `style` | object | No | — | Layer/entity colors Nested definition: see complete JSON schema. |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### reorder_feature

Move one feature in the tree of a part: before or after another feature, into a folder (at its start), to the top or the end. SolidWorks refuses a move before a feature it depends on (REFUSED, nothing moves); a sketch absorbed by a feature moves with it. The answer has the bodies the move changed (keep_geometry=true undoes such a move), the health of the tree and an undo call; not saved.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — | The feature to move minLength: `1` |
| `target` | string | No | — | The feature or folder of before, after and folder |
| `where` | string | No | `"after"` | enum: `["before", "after", "folder", "top", "end"]` |
| `keep_geometry` | boolean | No | `false` | Undo the move when a body changes |
| `checkpoint` | boolean | No | `true` | Copy the part to a checkpoint first (restore_checkpoint undoes) |
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### reset_namespace

Drop the names that execute_python(namespace="session") keeps between calls (they are also dropped when another document becomes active). COM-free.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### restart_solidworks

Verified SolidWorks restart. Use it after SOLIDWORKS_MEMORY_HIGH (get_executor_status: memory), and for a quarantined session whose MCP owner exited (owner_alive=false), then reconcile_session(operation_id). Lists open documents and refuses when any is unsaved, unless save_unsaved=true (saves the ones with a file first; a failed save stops the restart) or discard_unsaved=true; then exits SolidWorks, waits for the process to end, starts it and reconnects. The documents with a file open again in order, silently, the active one active again, listed with their revisions (reopen=false: none). Takes minutes: collect with wait_operation. While a call hangs (stuck_suspected; CAD_SESSION_BUSY): force=true ends SolidWorks by PID outside the queue once it has gone min_stuck_sec (300) without progress and its window does not answer, a dialog holds it or it used no CPU (NOT_STUCK with the numbers otherwise), frees the queue and opens the saved documents again; unsaved changes are lost.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `discard_unsaved` | boolean | No | `false` | Close unsaved documents without saving and end an unresponsive process |
| `save_unsaved` | boolean | No | `false` | Save every unsaved document that has a file, in place and silently, before the restart; one never saved still needs discard_unsaved |
| `reopen` | boolean | No | `true` | Open the documents that have a file again afterwards (a discarded one as last saved) |
| `force` | boolean | No | `false` | End a SolidWorks that hangs, outside the queue (the signs are checked) |
| `unconditional` | boolean | No | `false` | With force=true and discard_unsaved=true: end it without the check |
| `min_stuck_sec` | number | No | `300` | With force=true: how long the running call must have gone without progress minimum: `30` maximum: `7200` |
| `lease_token` | string | No | — | The token of session_lease when this session holds the lease |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### restore_checkpoint

Put a part back as it was at a checkpoint: close it, copy the checkpoint over the file, open it and return its revision. The state it replaces becomes a checkpoint first, so a restore can be undone the same way; a failed restore puts that state back. Refuses a part with unsaved changes unless discard_unsaved=true.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `checkpoint_id` | string | Yes | — | From create_checkpoint or list_checkpoints |
| `discard_unsaved` | boolean | No | `false` | Drop unsaved changes of the open part |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### revolve_boss

Revolve a profile sketch into a solid (FeatureRevolve2), or cut=true to remove material. The sketch must contain a centerline (sketch_contour type 'centerline') or provide axis_name (a reference axis). angle in degrees (360=full); thin_thickness in user units. Auto-verifies. In execute_python revolve_checked checks the result against the profile (python_build).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch_name` | string | No | — |  |
| `angle` | number | No | `360` |  |
| `axis_name` | string | No | — | Axis entity name (else sketch centerline) |
| `reverse` | boolean | No | `false` |  |
| `merge` | boolean | No | `true` |  |
| `thin` | boolean | No | `false` |  |
| `thin_thickness` | number | No | `1` |  |
| `cut` | boolean | No | `false` | Revolved cut instead of a boss (merge is ignored) |
| `feature_name` | string | No | — |  |
| `auto_verify` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### rollback_to

Move the rollback bar of a part before a feature, or back to the end ("end"). Features made while the bar is up go in at the bar. The answer has the bodies as they are at the bar, the health of the tree and the call that moves the bar back to the end.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `feature` | string | No | `"end"` | The bar goes before this feature; end: to the end of the tree minLength: `1` |
| `checkpoint` | boolean | No | `true` | Copy the part to a checkpoint first (restore_checkpoint undoes) |
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### route_hose

The shape a hose or a cable takes between two ports, without SolidWorks: an elastic rod held at both ends. Answers length_mm, min_bend_radius_mm and where, the gap to every obstacle near it and points for model.tube(name, points, radius) in the coordinates of the ports. Without length the most even bend is taken, and a longer one when that is tighter than min_bend_radius (lengthened). The rod bends around obstacles to keep clearance; 1.5 diameters at each port are left out of it. passed=false names the reason: BENDS_TOO_TIGHT, TOO_CLOSE or TOUCHES.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `start` | object | Yes | — | Where the hose begins: point and the direction it runs there, or a port of a part or of a component of an assembly (it leaves along the port axis; reverse turns that) Nested definition: see complete JSON schema. |
| `end` | object | Yes | — | Where it ends: point and the direction it still runs in, or a port (it comes in against the port axis) Nested definition: see complete JSON schema. |
| `diameter` | number | Yes | — | Outer diameter in mm exclusiveMinimum: `0` |
| `min_bend_radius` | number | No | — | Of the centre line, mm exclusiveMinimum: `0` |
| `length` | number | No | — | Cut length in mm, with both grips exclusiveMinimum: `0` |
| `obstacles` | array | No | — | maxItems: `64` Nested definition: see complete JSON schema. |
| `clearance` | number | No | `0` | Gap to keep, mm minimum: `0` |
| `grip` | number | No | `0` | Straight length inside each fitting, mm minimum: `0` |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### run_transaction

Execute a whitelisted operation sequence with checkpoint, invariants and rollback. For expert operations; execute_model_code already owns its transaction.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — |  |
| `operations` | array | Yes | — | Ordered {op,args,when} operations Nested definition: see complete JSON schema. |
| `checkpoint` | object | No | — | Checkpoint policy/path Nested definition: see complete JSON schema. |
| `invariants` | object | No | — | Post-commit invariants Nested definition: see complete JSON schema. |
| `on_failure` | string | No | — | enum: `["rollback", "leave_partial"]` |
| `idempotency_key` | string | No | — |  |
| `save_policy` | object | No | — | save_before/save_after_success policy Nested definition: see complete JSON schema. |
| `budget` | object | No | — | Elapsed/rebuild/solver/rollback limits Nested definition: see complete JSON schema. |
| `save_path` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` |  |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### save_document

Save the active document, or the open document of document_path, in place; filepath saves it as a copy (Save As). A filepath with the extension of another document type (a part as .SLDASM) or the file of another open document is refused (INVALID_TARGET, nothing saved). The answer names the document saved.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `filepath` | string | No | — | Save As path (optional): a copy under this name |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the open document to save in place; the server activates it first and gives the active document back afterwards. With filepath: this document is saved as filepath. Omitted: the active document |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### section_screenshot

Temporarily enable a section plane, frame and capture it, then disable the section and verify cleanup. Returns unreadable-frame diagnostics. Use for a specific internal-geometry question.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `path` | string | Yes | — | Output image path (.jpg/.png) |
| `plane` | string | No | `"Front"` | Front \| Top \| Right or exact plane feature name |
| `offset` | number | No | `0` | Section plane offset (user units) |
| `flip` | boolean | No | `false` | Flip which side is cut away |
| `orientation` | string | No | — | Optional named view before capture |
| `view_direction` | array | No | — | Nested definition: see complete JSON schema. |
| `up_direction` | array | No | — | Nested definition: see complete JSON schema. |
| `zoom_to_bodies` | array | No | — | Nested definition: see complete JSON schema. |
| `zoom_bbox` | object | No | — |  |
| `zoom_to_fit` | boolean | No | `true` |  |
| `keep_section` | boolean | No | `false` | Leave the section view ON after capture |
| `width` | integer | No | — |  |
| `height` | integer | No | — |  |
| `compress` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### select_face_by_ray

Select a face by ray with a given Mark, for reference end/start-conditions (more reliable than SelectByID2 at rounded coordinates). Coords in user units; hits only VISIBLE bodies.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `origin` | array | Yes | — | Nested definition: see complete JSON schema. |
| `direction` | array | Yes | — | Nested definition: see complete JSON schema. |
| `mark` | integer | No | `0` |  |
| `append` | boolean | No | `false` |  |
| `radius` | number | No | `0.01` |  |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### server_memory

Memory of the MCP server process itself (not SolidWorks): private MB, every cache with its entries and MB, object types, and with tracemalloc the lines that allocated most. clear_caches=true empties the draft caches (limited to SOLIDWORKS_MCP_DRAFT_CACHE_MB, 512). start_tracing=true starts tracemalloc (it sees only later allocations; SOLIDWORKS_MCP_TRACEMALLOC=1 starts it with the server).

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `start_tracing` | boolean | No | `false` |  |
| `stop_tracing` | boolean | No | `false` |  |
| `top` | integer | No | `12` | minimum: `1` maximum: `50` |
| `object_types` | boolean | No | `true` |  |
| `clear_caches` | boolean | No | `false` |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### session_lease

A lease of SolidWorks for one session: acquire with a label gives a token. While it holds, every call that changes documents needs it as lease_token (expert_tools: beside name) and is refused with SESSION_LEASED without; reading needs none, and no restart happens. acquire with wait_sec waits for the end of another lease and of the operation that runs. renew keeps it (ttl_sec, default 3600). release ends it and lists the documents opened under it; close_opened=true closes the unchanged ones. It also ends when its server process is gone. Take it in a message of its own and build after the answer.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `action` | string | No | `"status"` | enum: `["status", "acquire", "renew", "release"]` |
| `label` | string | No | — | maxLength: `80` |
| `ttl_sec` | number | No | `3600` | minimum: `60` maximum: `14400` |
| `token` | string | No | — |  |
| `wait_sec` | number | No | `0` | acquire: wait this long for another session (a client with a shorter call limit repeats the call) minimum: `0` maximum: `3600` |
| `close_opened` | boolean | No | `false` | release: close the documents opened under the lease; one with unsaved changes stays open |
| `force` | boolean | No | `false` | Take or end a lease another session holds (ask the user first) |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### set_body_color

Appearance: colour whole bodies, optionally with transparency, preserving other material properties; one body (name, rgb) or many in one call (colors: {body: rgb}). rgb accepts 0-255, 0-1 when all values are at most 1, or "#rrggbb". Writes are VT_R8 arrays and read back. Face-level colours: set_face_colors; colours in the program: model.appearance.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | No | — |  |
| `rgb` | See schema | No | — | [r,g,b] 0-255 (or 0-1) or "#rrggbb" |
| `colors` | object | No | — | Several bodies at once: {"Torso": [46,48,52], "ChestPlate": "#4e7db6"} |
| `transparency` | number | No | — | Optional 0.0-1.0 (unchanged if omitted) |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### set_body_transparency

Set body transparency from 0 (opaque) to 1 (invisible), preserving colour; verified by read-back.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — |  |
| `transparency` | number | No | `0.5` |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### set_face_colors

Appearance / colour / paint faces of the active part by rules, one call for the whole model: [{rgb, component | body | feature, surface_kind, bbox, normal_dir, inside_outline, transparency, label}]. component covers the faces made by that program component and by the components it consumed; later rules win; mirrored bodies copy the colour of the mirror-image face (propagate_mirror). keep=true keeps the rules in the part: execute_python that changes the tree, delete_features, shape edits and apply_colour_rules colour new faces again (a label replaces its kept rule); each time they paint every face of the part, a minute or more with dozens of rules on a large part. Every write is read back; the answer counts faces per colour and body; mirror and pattern instances take the colours of their seed at every rebuild (instance_colours; keep_instance_colours=true keeps the written ones). Does not save: save_document keeps the colours and rules. In a shape program, model.appearance does the same after every build.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `rules` | array | Yes | — | minItems: `1` maxItems: `256` Nested definition: see complete JSON schema. |
| `propagate_mirror` | boolean | No | `true` |  |
| `keep_instance_colours` | boolean | No | `false` | Switch PropagateVisualProperty off on the mirrors and patterns whose instances the rules colour, so the colours stay after a rebuild |
| `keep` | boolean | No | `false` | Keep the rules in the part and colour new faces again after later changes |
| `document_path` | string | No | — | Saved part to colour; default the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### set_part_color

Colour whole parts with one value each (no face is touched, an edit keeps it): parts by path, or every part of an assembly except those that show colours of their own (kept). A component the assembly shows in the colour its part had gets the new one and keeps its transparency (components). Shape and revision stay, the parts are saved with their records; closed ones are opened and closed again. dry_run=true reads the colours. In a program: model.part_color.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `rgb` | See schema | No | — | [r,g,b] 0-255 or "#rrggbb" |
| `transparency` | number | No | — | 0 opaque; as it is by default minimum: `0` maximum: `1` |
| `look` | string | No | — | Shine; matte is a filament enum: `["matte", "satin", "gloss"]` |
| `parts` | array | No | — | Absolute .SLDPRT paths minItems: `1` maxItems: `400` Nested definition: see complete JSON schema. |
| `assembly` | string | No | — | Absolute .SLDASM path: all its parts |
| `exclude` | array | No | — | Parts or components of the assembly to leave as they are Nested definition: see complete JSON schema. |
| `components` | string | No | `"same"` | Components with an appearance in the assembly: those in the colour of their part, all, or none enum: `["same", "all", "keep"]` |
| `save` | boolean | No | `true` |  |
| `dry_run` | boolean | No | `false` |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### set_sketch_plane

Put a sketch onto another plane (Front, Top, Right or a plane name): the fix for a sketch whose plane is gone. By default the geometry must stay: when a body changes (volume beyond 1e-5 of it, faces or box) the sketch goes back onto its plane, or the part back to the checkpoint, and the answer is GEOMETRY_CHANGED with the differences; keep_geometry=false moves it on purpose. The answer has the bodies, the health of the tree and an undo call; not saved.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `sketch` | string | Yes | — | Name of the sketch minLength: `1` |
| `plane` | string | Yes | — | Front, Top, Right or a plane name minLength: `1` |
| `keep_geometry` | boolean | No | `true` | Undo the change when a body changes |
| `checkpoint` | boolean | No | `true` | Copy the part to a checkpoint first (restore_checkpoint undoes) |
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### set_units

Set default unit for dimensions.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `unit` | string | Yes | — | enum: `["mm", "inch", "m", "cm"]` |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### set_view_orientation

Set the camera orientation (named view or custom view_direction/up_direction) and optionally zoom to fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `orientation` | string | No | `"isometric"` |  |
| `view_direction` | array | No | — | Nested definition: see complete JSON schema. |
| `up_direction` | array | No | — | Nested definition: see complete JSON schema. |
| `zoom_to_fit` | boolean | No | `true` |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

### shell

Hollow the body to a wall thickness, removing the faces hit by face_rays (which hit only VISIBLE bodies). No face_rays = closed hollow. thickness in user units. Auto-verifies.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `thickness` | number | No | `2` |  |
| `face_rays` | array | No | — | Rays selecting faces to remove Nested definition: see complete JSON schema. |
| `outward` | boolean | No | `false` |  |
| `feature_name` | string | No | — |  |
| `auto_verify` | boolean | No | `true` |  |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### show_body

Show a hidden body by name.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `name` | string | Yes | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### sketch_contour

Draw model-space line/arc/centerline segments in a sketch; coordinates use user units. plane or face_ray creates the sketch. Checks closure and self-intersection; close=false permits an open chain. Automatically verifies Normal To and Fit.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `plane` | string | No | — | Plane to create sketch on (if no active sketch) enum: `["Front", "Top", "Right"]` |
| `face_ray` | object | No | — | {'origin':[x,y,z],'direction':[dx,dy,dz]} to sketch on a face Nested definition: see complete JSON schema. |
| `segments` | array | Yes | — | Segments in MODEL coords. line: {type,start[x,y,z],end}. arc: {type,center,start,end,direction}. centerline: {type,start,end} (construction/revolve axis) Nested definition: see complete JSON schema. |
| `add_to_db` | boolean | No | `true` |  |
| `close` | boolean | No | `true` | Expect a closed contour and error if it is not (false = partial chain, skip strict check) |
| `unit` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### solve_camera

The camera of a photograph (or a parallel view) from points known on the model, without SolidWorks: answers camera, the error of every point in pixels, rms_px, suspect (one point named or clicked wrongly) and the photo with the points marked. Six or more points, spread over the depth, make a safe camera; four on one face still answer. overlay_model draws the model over the photo with it, photo_to_model turns pixels into model coordinates, observe_with goes into cameras of observe_model.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `points` | array | Yes | — | minItems: `4` maxItems: `256` Nested definition: see complete JSON schema. |
| `image` | string | No | — | Absolute path of the photo |
| `size_px` | array | No | — | [width, height] when there is no file minItems: `2` maxItems: `2` Nested definition: see complete JSON schema. |
| `kind` | string | No | `"auto"` | enum: `["auto", "perspective", "orthographic"]` |
| `cropped` | boolean | No | `false` | The photo was cut out of a larger one: its middle is not the middle of the lens |
| `lens` | boolean | No | `false` | Also solve the bend of a wide lens (k1) |
| `save_path` | string | No | — | Absolute .json to keep the camera in |
| `directory` | string | No | — | Absolute folder of the picture |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### split_part_to_assembly

Make one part file per group of bodies of a saved multibody part and an assembly of them in the same place. Every body keeps its name and colours (face, feature, body and part colours as shown). link="none" (default): a part file holds copies of its own bodies only, with no external reference, and the colour rules the source keeps for them (set_face_colors keep=true); link="derived" inserts the whole source with a live link (every file holds the whole source and follows it). groups: {part name: [body names]}; bodies in no group come back in left_out. The parts go to directory as &lt;name&gt;.SLDPRT, the assembly to assembly_path with every component fixed at the origin; the answer compares the volumes with the source and counts live external references. The new assembly is the active document afterwards.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `document_path` | string | Yes | — | Absolute path of the saved multibody part |
| `groups` | object | Yes | — | {part name: [body names]}: one part file per entry |
| `directory` | string | Yes | — | Absolute folder for the part files |
| `assembly_path` | string | Yes | — | Absolute path of the new .SLDASM |
| `link` | string | No | `"none"` | enum: `["none", "derived"]` |
| `overwrite` | boolean | No | `false` |  |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### suppress_features

Suppress or unsuppress features of a part in one call. Suppressing a feature suppresses what depends on it (also_changed); unsuppressing brings back the named features only, unless dependents=true. Bodies that come back get their names again (SolidWorks gives them default names). A checkpoint is taken first; the answer has the bodies changed, the health of the tree with new problems named and an undo call; the part is not saved.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `names` | array | Yes | — | Feature names minItems: `1` maxItems: `200` uniqueItems: `true` Nested definition: see complete JSON schema. |
| `state` | string | No | `"suppressed"` | enum: `["suppressed", "unsuppressed"]` |
| `dependents` | boolean | No | `false` | Unsuppress: what was suppressed with them comes back too |
| `checkpoint` | boolean | No | `true` | Copy the part to a checkpoint first (restore_checkpoint undoes) |
| `document_path` | string | No | — | Absolute path of the part; it is activated or opened. Default: the active document |
| `allow_unsaved_document` | boolean | No | `false` | Explicitly allow first geometry in an unsaved document |
| `save_path` | string | No | — | Save unsaved document before first geometry |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### sync_model_graph

Diff and apply a whitelisted expert operation DAG transactionally. Retained for operation graphs beyond shape constructors; execute_model_code owns ordinary shape dependencies.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `graph_id` | string | Yes | — |  |
| `nodes` | array | Yes | — | DAG nodes Nested definition: see complete JSON schema. |
| `mode` | string | No | — | enum: `["plan", "apply"]` |
| `invariants` | object | No | — | Graph invariants Nested definition: see complete JSON schema. |
| `save_path` | string | No | — |  |
| `allow_unsaved_document` | boolean | No | — |  |
| `budget` | object | No | — | Stop-loss limits |
| `ui_guard` | object | No | — | Watchdog and known-dialog policy |
| `recovery` | object | No | — | Finite recovery policy; auto retry is capped at one |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `idempotency_key` | string | No | — | Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it. minLength: `1` maxLength: `256` |
| `document_path` | string | No | — | Absolute path of the saved document the call works on: the server opens or activates it first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the active document. Omitted: the active document. Required with idempotency_key or plan_id |
| `expected_revision` | string | No | — | Starting revision from get_model_context; required with idempotency_key or plan_id |

### take_screenshot

Capture the active document with optional orientation and body/bbox framing. full_window includes the UI; zoom_to_fit=false preserves framing. frame_unreadable=true is failed visual evidence. For revision-bound multiview capture use observe_model.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `path` | string | Yes | — | Output image path (.jpg/.png) |
| `orientation` | string | No | — | isometric, front, back, left, right, top, bottom, trimetric, dimetric |
| `view_direction` | array | No | — | Custom look direction [dx,dy,dz] Nested definition: see complete JSON schema. |
| `up_direction` | array | No | — | Nested definition: see complete JSON schema. |
| `zoom_to_fit` | boolean | No | `true` | Fit part to window before capture (default on) |
| `zoom_to_bodies` | array | No | — | Frame the view on these bodies (overrides zoom_to_fit) Nested definition: see complete JSON schema. |
| `zoom_bbox` | object | No | — | Frame on {'min':[x,y,z],'max':[x,y,z]} in user units (overrides zoom_to_fit) |
| `width` | integer | No | — |  |
| `height` | integer | No | — |  |
| `compress` | boolean | No | `true` |  |
| `full_window` | boolean | No | `false` | Capture the WHOLE SolidWorks window (ribbon, tree, status bar) for debugging, not just the model. Overlapping windows will appear. |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |
| `return_images` | string | No | — | thumbnails 256 px (default), inline full size, or paths enum: `["paths", "thumbnails", "inline"]` |

### zoom_to

Center the live working view on named bodies, a feature or a bbox with margin. Use before focused expert/raw edits; observe_model restores this working view after its captures.

| Input | Type | Required | Default | Description and constraints |
|---|---|---|---|---|
| `bodies` | array | No | — | Body names to frame Nested definition: see complete JSON schema. |
| `feature` | string | No | — | Feature name to frame |
| `bbox` | object | No | — | {'min':[x,y,z],'max':[x,y,z]} in user units |
| `margin` | number | No | `0.15` | Margin fraction of the largest span |
| `unit` | string | No | — |  |
| `execution_timeout_sec` | number | No | — | How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result. maximum: `1200.0` exclusiveMinimum: `0` |

## Maintaining this reference

```powershell
python scripts/generate_tool_docs.py
python scripts/generate_tool_docs.py --check
```

Generation only reads tool definitions. It does not connect to or modify SOLIDWORKS.
