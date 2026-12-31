# Expert tool routing and lifecycle

The live catalog owns signatures and schemas. Discover only what is needed:

```json
{"action":"list","query":"sweep"}
{"action":"describe","name":"create_swept_member"}
{"action":"call","name":"open_document","arguments":{"filepath":"D:/Parts/Part.SLDPRT"}}
```

These are `expert_tools` arguments. `query` matches a case-insensitive literal
substring of the tool name or description; use one keyword or a tool name.
For example, change an existing body colour through the available tool:

```json
{"action":"list","query":"color"}
{"action":"describe","name":"set_body_color"}
{"action":"call","name":"set_body_color","arguments":{"name":"Body","rgb":[200,200,205]}}
```

Use the actual body name from `get_model_context`. Nested `arguments` are checked
against the schema from `describe` (6.35): an undeclared key answers
`INVALID_ARGUMENT` with `unknown`, `allowed` and `did_you_mean` instead of being
ignored; `tool` and `args` are accepted for `name` and `arguments`, `path` for
`filepath` or `document_path`, and listed under `normalized`. Calls use the same serial STA, receipts and
recovery as direct tools. `SOLIDWORKS_MCP_TOOL_PROFILE=expert` exposes the full
catalog after server restart; it is unnecessary for ordinary shape modeling.
Public dimensions generally use user units; raw COM uses metres. Read each
schema for local/model coordinates, angles and scope.

## Choose a route

| Need outside shape constructors | Expert tools / reference |
|---|---|
| Open/save/close or assemblies | `open_document` (silent since 6.45; `external_references`: `skip`, `load`, `ask`), `save_document`, `close_document`, `create_new_assembly` (shape tools open or activate `document_path` themselves); `import_file(path)` (6.46.0rc28) opens a STEP, IGES or Parasolid file as a new part with its bodies, kernel faults and the repair (3D Interconnect off unless `interconnect=true`; meshes are read by `probe_reference`, not imported) |
| External references of a part (Insert Part and other links) | `list_external_references` (status of each link), `break_external_references` (once, with a checkpoint and proof that no body changed; never `insert_features=true`) |
| Undo point before an expert or raw edit of a part | `create_checkpoint`, `list_checkpoints`, `restore_checkpoint`; `execute_python(checkpoint=true)`; [transactions-and-safety.md](transactions-and-safety.md#checkpoints-of-a-part) |
| Errors of the feature tree, broken references | `feature_health` (the What's Wrong list in 0.1 s; `scope`, `rebuild`, `end_refs` (slow: a rollback each), `sketch_relations`). `rebuild` and `end_refs` set the save flag of the part: the answer says so (`document_dirty`, `dirtied_by`), `save_document` clears it |
| Delete features | `delete_features(names)`: exactly the named ones, dependents listed first (`DELETE_CASCADE_REFUSED` unless `allow_cascade`), `dry_run`, checkpoint and undo; `delete_feature` is the same with one name. Never raw `DeleteSelection2(1)`: 1 deletes the children |
| Suppress, move or group features; a sketch onto another plane; the rollback bar (6.46.0rc18) | `suppress_features(names, state, dependents)`, `set_sketch_plane(sketch, plane)` (`GEOMETRY_CHANGED` and the sketch put back when a body would change, unless `keep_geometry=false`), `group_features(names, folder)`, `reorder_feature(name, target, where)`, `rollback_to(feature)`: each with a checkpoint, the bodies compared, the health of the tree and an undo call |
| What's Wrong dialog in the way | Closed by the next call (`closed_dialogs`) or `recover_environment` (without a policy since 6.37; `dialog_policy={"rebuild_error": "close"}` also while `SOLIDWORKS_MCP_REBUILD_DIALOGS=1` keeps it); any other dialog is answered by a person |
| Session recovery after a lost MCP process | `restart_solidworks`, then `reconcile_session` |
| A call that hangs (`stuck_suspected` in its RUNNING answer) | `restart_solidworks(force=true)`: ends SolidWorks by PID outside the queue once the signs hold (`min_stuck_sec` without progress, and a window that does not answer, a dialog that holds it or no CPU time; `NOT_STUCK` otherwise), opens the documents that were open again; unsaved changes are lost |
| Memory of the MCP server process | `server_memory` (`clear_caches=true` empties the draft caches, `start_tracing=true` for the allocating lines) |
| A long operation that is no longer wanted | `cancel_operation`: stops between two native calls and puts the document back; withdraws a `QUEUED` call |
| Earlier states of a program part or assembly | `history(document_path, pin=, state=, unpin=)`, then `execute_model_code(mode="revert", to=...)` |
| Documents that use a changed part (mirrored parts, assemblies, drawings) | `rebuild_references(document_path, directory)`; `dry_run=true` lists them |
| A bought part that holds only graphics | `bind_mesh(document_path, stl=...)`: the assembly checks measure it from then on |
| How a mechanism moves | `drive_mate(document_path, mate, values, views=)`; does it touch: `inspect_model(checks="asm.check.motion(mate=..., values=...)")` |
| A hose or a cable between two ports | `route_hose(start, end, diameter, min_bend_radius=, obstacles=)` |
| Photograph, sketch on a photograph, scanned drawing | `solve_camera`, then `overlay_model` and `photo_to_model`; `blueprint` |
| Dimensions out of a triangle mesh | `mesh_geometry(mode)`: `cad_faces`, `sketch`, `stations`, `features`, `mate_search`, `overlap` |
| Walls, slots and rows for the printer | `print_check(mode)` on a part, a draft or an STL |
| Print files that follow the parts | `export_print_set(directory, assembly= or items=)`, `identify_print(file)` |
| The project for somebody else | `pack_and_go(document_path, directory)` |
| Release SolidWorks memory (`SOLIDWORKS_MEMORY_HIGH`) | `restart_solidworks(save_unsaved=true)`: saves the documents that have a file, restarts and opens them again (since 6.43 every saved document reopens; `save_unsaved` since 6.44) |
| Colour / transparency of an existing body, of whole parts | `set_body_color`, `set_body_transparency`; `set_part_color(rgb, parts= or assembly=)` |
| Review of a modeling run | `get_session_report` (calls, failures, answer sizes, slowest operations) |
| UI state when a call is blocked | `get_environment_status` (never gated by the modal check) |
| Custom constrained sketch | `create_parametric_sketch`, `add_dimensions_batch` |
| Partial model-space contour | `sketch_contour`; sketch-local edits: `draw_*` |
| Extrude/cut with custom end conditions | `advanced_extrude`, `advanced_cut`; explicitly scope multibody cuts. In `execute_python`, `extrude_checked` (6.37) adds draft, "up to body" and checks by rays and volume, trying the flag variants until one matches. Before 6.35 `up_to_surface`, `offset_from_surface` and `through_next` sent other end conditions; flags learned then need checking ([patterns.md](patterns.md#7-verified-boss-vs-cut-flag-combinations)) |
| Custom revolve/sweep profiles | `create_revolved_body`, `create_swept_member`. In `execute_python`, `sweep_checked(kind, path, diameter= \| profile=)` (6.46.0rc18) sweeps or cuts along a path sketch with the same native sweep and checks the result against the path; `revolve_checked(kind, sketch, axis=None, angle=360)` (6.46.0rc21) revolves a boss or a cut and checks it against Pappus; `revolve_boss` takes `cut=true` |
| Native shell, feature pattern or mirror in a hand-built part | Describe the concrete operation; [patterns.md](patterns.md). In a shape program these are constructors: `model.fillet`, `model.chamfer`, `model.pattern`, `model.mirror` |
| Planar insert and host pocket in a hand-built part | `create_multibody_insert`. An insert cut out of the host itself (its top the host surface; the floor at a depth, a sheet or a plane) with its pocket and checks: `insert_and_pocket` in `execute_python` (6.46.0rc17). In a shape program start from a template: `model_api_lookup("template:inlay")`, `"template:pin_socket"`, `"template:curved_inlay"` |
| Actual raster conversion | `image_to_sketch`; [vectorization.md](vectorization.md) |
| Calibrated geometry comparison | `compare_sketches`, `compare_sketch_to_reference`, `compare_body_silhouette_to_image` (a subset of bodies, line drawings, an explicit affine transform). The ordinary likeness check of a whole model is the main tool `compare_reference(source="native")` |
| A ray-selected entity | `probe_ray`, `probe_rays`, `select_face_by_ray`; visible bodies only. Since 6.37 `probe_rays` for faces and bodies is one `RayIntersections` call with normals and face ids; thousands of rays or a height map: `ray_cast` and `height_map` in `execute_python` |
| Live focus / internal view | `zoom_to`, `section_screenshot`; [working-view.md](working-view.md) |
| Turntable of the model for a screen recording | `present_model`: `prepare`, `start`, `stop` (COM-free, also while turning), `restore` |
| Additional export formats / selected bodies | `export_file`, `export_bundle` |
| Bounded expert operation sequence or DAG | `run_transaction`, `execute_cad_plan`, `sync_model_graph` |
| Unsupported native API / failure diagnosis | `execute_python`; a long run answers `RUNNING` with the last lines of its output and `wait_operation` collects it. [transactions-and-safety.md](transactions-and-safety.md) |
| Script files and shared helpers | `execute_python(script_path, args, document_path, namespace="session")`, `register_helpers(paths)` (`clear=true` empties the list; Kiro drops `paths=[]`), `reset_namespace` (6.37, COM-free); the helpers in mm: `model_api_lookup("python")` and [patterns.md](patterns.md#16-traps-in-execute_python-and-their-helpers); the script runs inside `CommandInProgress` (6.44.0rc6, `command_in_progress=false` outside) |

Do not wrap a shape call in another transaction. Zero faces on a consumed or
reference feature is not by itself a defect. Inspection and geometry validation
belong at useful boundaries, not after every line. Read exact scope/ray/selection
rules before custom operations; the compiler already handles them for shapes.

## Deprecated compatibility tools

Deprecation is visible in descriptions and `solidworks-mcp/deprecation` metadata;
`expert_tools list` also returns `deprecated` and `replacements`. Existing call
names, schemas and dispatch remain available. No automatic argument rewriting
occurs. `describe` contains migration details.

| Deprecated | Replacement | Migration |
|---|---|---|
| `extrude_sketch` | `advanced_extrude` | Map Blind/MidPlane arguments; use guarded verification |
| `cut_extrude` | `advanced_cut` | Map end condition; explicitly name affected bodies |
| `compare_sketch_to_image` | `compare_sketch_to_reference` | Same comparison arguments |
| `get_job_result` | `wait_operation` | `wait_operation(operation_id=<job_id>, wait_sec=<timeout>)`; no longer in the main tool list |
| `execute_python_async` | `execute_python` | Same code; when the call answers `RUNNING`, collect it with `wait_operation` |
| `list_jobs` | `get_executor_status`, `get_session_report` | One operation by `operation_id`, or the session summary |
| `create_semantic_primitive` | Concrete operation below | Unwrap its `parameters`; some kinds need translation |

Dispatcher kinds map to `create_revolved_body` (`revolved_shell`),
`create_swept_member` (`tubular_member`), `create_multibody_insert`
(`clearance_insert`, `clearance_pocket`, `cap_and_opening`), `shell`
(`uniform_shell`), `mirror_feature` (`symmetric_pair`), and the corresponding
linear/circular pattern. `hole_or_rib_array` selects a concrete pattern and drops
the dispatcher selector. `capsule_profile` needs a `create_parametric_sketch`
with two semicircles and two tangent lines; it is not a drop-in rename.
`printable_hinge` becomes its explicit `execute_cad_plan` with checkpoint/rollback
and existing invariants; it never inferred a hinge automatically.

The last three became redundant when every long call started to answer
`RUNNING` (6.25.0); they are marked since 6.29.4.

Expert does not mean deprecated. Custom profiles, raw API, operation DAGs and
alternate export contracts remain useful and have no full shape-API replacement.
