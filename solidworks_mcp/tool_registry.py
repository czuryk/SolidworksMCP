"""Schemas and dispatch for the v6 high-level tool set."""

from __future__ import annotations

import inspect
from typing import Any, Dict

from mcp.types import Tool
from .shape_tools import SHAPE_TOOLS, SHAPE_TOOL_NAMES


def _object(description, properties=None, required=None):
    return {"type": "object", "description": description,
            "properties": properties or {}, "required": required or [],
            "additionalProperties": True}


def _array(description, items=None):
    return {"type": "array", "description": description,
            "items": items or {"type": "object",
                               "additionalProperties": True}}


NEW_TOOLS = SHAPE_TOOLS + [
    Tool(name="run_transaction",
         description='Execute a whitelisted operation sequence with checkpoint, invariants and rollback. For expert operations; execute_model_code already owns its transaction.',
         inputSchema=_object("Transactional CAD operation", {
             "name": {"type": "string"},
             "operations": _array("Ordered {op,args,when} operations"),
             "checkpoint": _object("Checkpoint policy/path"),
             "invariants": _object("Post-commit invariants"),
             "on_failure": {"type": "string", "enum": ["rollback", "leave_partial"]},
             "idempotency_key": {"type": "string"},
             "save_policy": _object("save_before/save_after_success policy"),
             "budget": _object("Elapsed/rebuild/solver/rollback limits"),
             "save_path": {"type": "string"},
             "allow_unsaved_document": {"type": "boolean", "default": False}},
             ["name", "operations"])),
    Tool(name="execute_cad_plan",
         description='Run a bounded expert operation plan with $steps.N result references and predefined conditions. Use execute_model_code for ordinary shape composition.',
         inputSchema=_object("CAD plan", {
             "plan_id": {"type": "string"}, "operations": _array("Plan steps"),
             "transaction": _object("Checkpoint/rollback policy"),
             "invariants": _object("Plan invariants"),
             "unit": {"type": "string"}, "budget": _object("Plan budget"),
             "save_path": {"type": "string"},
             "allow_unsaved_document": {"type": "boolean", "default": False}},
             ["plan_id", "operations"])),
    Tool(name="create_parametric_sketch",
         description='Create named primitives, relations, dimensions and equations atomically with one rebuild, topology checks and rollback. Automatically verifies 2D working-view orientation and fit.',
         inputSchema=_object("Parametric sketch", {
             "name": {"type": "string"},
             "plane": {"type": "string", "enum": ["Front", "Top", "Right"]},
             "unit": {"type": "string"},
             "entities": _array("Entities with stable id and type"),
             "constraints": _array("Topological/geometric relations"),
             "dimensions": _array("Batch dimensions"),
             "equations": _array("Dimension equations"),
             "solve": _object("Definition target and guard policy"),
             "validation": _object("Contour/entity limits"),
             "transaction": _object("Rollback/checkpoint policy"),
             "idempotency_key": {"type": "string"},
             "output_mode": {"type": "string",
                             "enum": ["locked_trace", "minimal_parametric",
                                      "reference_spline", "construction_reference"]}},
             ["name", "entities"])),
    Tool(name="add_dimensions_batch",
         description='Add driving dimensions in one rebuild with verified values and atomic rollback. Suppresses/restores the value-entry dialog and fits an activated sketch.',
         inputSchema=_object("Dimension batch", {
             "sketch_name": {"type": "string"},
             "dimensions": _array("Dimension requests"),
             "suppress_modify_dialog": {"type": "boolean", "default": True},
             "rebuild": {"type": "string", "enum": ["once", "none"]},
             "rollback_on_failure": {"type": "boolean", "default": True},
             "guard_policy": {"type": "string",
                              "enum": ["operation_scoped", "session_scoped",
                                       "leave_disabled"]},
             "unit": {"type": "string"}}, ["sketch_name", "dimensions"])),
    Tool(name="analyze_sketch_dof",
         description="Explain under/over-definition per entity: coordinates, "
                     "free motions, connectivity, minimal recommendations, "
                     "conflict candidates, and Fix-quality warnings.",
         inputSchema=_object("DOF analysis", {
             "sketch_name": {"type": "string"},
             "include_recommendations": {"type": "boolean", "default": True}},
             ["sketch_name"])),
    Tool(name="get_session_metrics",
         description='Read runtime counters of the expert transaction layer: rebuild/rollback counts, per-tool timings and the progress of the active operation. To review a modeling run (calls, answer sizes, slowest operations) use get_session_report.',
         inputSchema=_object("Metrics")),
    Tool(name="get_capabilities",
         description='Inspect installed interfaces, operations, backends, export formats and limits when diagnosing an unsupported operation. Reports optional vectorization weights, missing files, model paths and CUDA readiness. Ordinary modeling starts with get_model_context.',
         inputSchema=_object("Capabilities")),
    Tool(name="recover_environment",
         description='Apply a bounded recovery policy: inspect UI, clear selection, exit sketch, repair Freeze Bar and at most one explicitly requested retry. Refuses while a dialog is open, except What\'s Wrong (the rebuild error list): it clicks its Close button, as every call does when What\'s Wrong is the only window in the way, and returns the feature errors it listed (feature_health); dialog_policy={"rebuild_error": "close"} closes it also with SOLIDWORKS_MCP_REBUILD_DIALOGS=1. Any other dialog is answered by a person in SolidWorks. Does not resolve an unknown COM outcome.',
         inputSchema=_object("Recovery request", {
             "retry_operation": _object("Optional {op,args} retry"),
             "max_retries": {"type": "integer", "minimum": 0, "maximum": 1},
             "dialog_policy": {"type": "object", "additionalProperties": False,
                               "properties": {"rebuild_error": {"type": "string", "enum": ["close"]}},
                               "description": 'Only {"rebuild_error": "close"}: close What\'s Wrong even when '
                                              'automatic closing is off'}})),
    Tool(name="create_checkpoint",
         description='Copy the active (or named) saved part to a checkpoint: its saved bytes in about a second, or a '
                     'silent SaveAs copy when it has unsaved changes (up to a minute and a half on a part of 1500 '
                     'features: save_document first). restore_checkpoint(checkpoint_id) puts it back; '
                     'list_checkpoints shows those of a part (the last 10 are kept, per part). '
                     'execute_python(checkpoint=true) takes one before a script and names it when the script fails.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "label": {"type": "string", "maxLength": 120, "description": "What the checkpoint is for"},
             "document_path": {"type": "string",
                               "description": "Absolute path of the part; it is activated or opened. Default: the "
                                              "active document"}}}),
    Tool(name="list_checkpoints",
         description='Checkpoints of a part, newest first: id, label, time, size, feature and body counts, and '
                     'whether unsaved changes were included.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "document_path": {"type": "string", "description": "Absolute path of the part. Default: the active "
                                                                "document"}}}),
    Tool(name="restore_checkpoint",
         description='Put a part back as it was at a checkpoint: close it, copy the checkpoint over the file, open it '
                     'and return its revision. The state it replaces becomes a checkpoint first, so a restore can '
                     'be undone the same way; a failed restore puts that state back. Refuses a part with unsaved '
                     'changes unless discard_unsaved=true.',
         inputSchema={"type": "object", "additionalProperties": False, "required": ["checkpoint_id"], "properties": {
             "checkpoint_id": {"type": "string", "description": "From create_checkpoint or list_checkpoints"},
             "discard_unsaved": {"type": "boolean", "default": False,
                                 "description": "Drop unsaved changes of the open part"}}}),
    Tool(name="split_part_to_assembly",
         description='Make one part file per group of bodies of a saved multibody part and an assembly of them in '
                     'the same place. Every body keeps its name and colours (face, '
                     'feature, body and part colours as shown). link="none" (default): a part file holds copies of '
                     'its own bodies only, with no external reference, and the colour rules the source keeps for them '
                     '(set_face_colors keep=true); link="derived" inserts the whole source with a live link (every '
                     'file holds the whole source and follows it). groups: {part name: [body names]}; '
                     'bodies in no group come back in left_out. The parts go to directory as <name>.SLDPRT, the '
                     'assembly to assembly_path with every component fixed at the origin; the answer compares the '
                     'volumes with the source and counts live external references. The new assembly is the active '
                     'document afterwards.',
         inputSchema={"type": "object", "additionalProperties": False,
                      "required": ["document_path", "groups", "directory", "assembly_path"], "properties": {
             "document_path": {"type": "string", "description": "Absolute path of the saved multibody part"},
             "groups": {"type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}},
                        "description": "{part name: [body names]}: one part file per entry"},
             "directory": {"type": "string", "description": "Absolute folder for the part files"},
             "assembly_path": {"type": "string", "description": "Absolute path of the new .SLDASM"},
             "link": {"type": "string", "enum": ["none", "derived"], "default": "none"},
             "overwrite": {"type": "boolean", "default": False}}}),
    Tool(name="import_file",
         description='Open a STEP, IGES or Parasolid file as a new part and diagnose it: every solid body with '
                     'volume, faces and kernel faults (IBody2.Check3), sheet bodies, the features the import made, and '
                     'the repair of a faulty body (delete_face with a patch). A STEP holding an assembly comes in as '
                     'that assembly with its components. 3D Interconnect is off unless interconnect=true; system '
                     'options are restored; a modal dialog left open is closed and named (dialogs_closed). A mesh '
                     '(.stl, .3mf, .obj, .ply) is cleaned first (vertices welded, degenerate and repeated facets '
                     'dropped, normals from the winding: cleaning) and imported silently as a graphics body (default), '
                     'a surface or a solid (closed, up to 40000 facets); with save_as the cleaned mesh is kept '
                     'beside the part (<part>.mesh.stl) and assembly checks measure the part by it. save_as saves the '
                     'part (.SLDPRT) or the assembly and its parts beside it (.SLDASM) in a folder made for it. A '
                     'failure after the file opened names what stays open (IMPORT_FAILED, SAVE_FAILED, document).',
         inputSchema={"type": "object", "additionalProperties": False, "required": ["path"], "properties": {
             "path": {"type": "string", "description": "Absolute path of an existing STEP, IGES, Parasolid, STL, 3MF, "
                                                       "OBJ or PLY file"},
             "interconnect": {"type": "boolean", "default": False,
                              "description": "Keep the part linked to the file (3D Interconnect, MBimport feature)"},
             "body": {"type": "string", "enum": ["graphics", "surface", "solid"],
                      "description": "A mesh: the body it becomes (default graphics)"},
             "units": {"type": "string", "enum": ["mm", "cm", "m", "inch"],
                       "description": "A mesh: the unit of its coordinates (default mm)"},
             "save_as": {"type": "string", "description": "New absolute .SLDPRT path to save the imported part "
                                                          "(.SLDASM for a STEP that holds an assembly: its parts are "
                                                          "saved beside it)"}}}),
    Tool(name="list_external_references",
         description='External references of the active (or named) part: model, feature, status (broken, locked, '
                     'in_context, out_of_context, dangling). A part with references that are not broken opens with '
                     'the dialog "Open External Referenced documents" unless it is opened silently.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "document_path": {"type": "string", "description": "Absolute path of the part. Default: the active "
                                                                "document"}}}),
    Tool(name="break_external_references",
         description='Break the external references of the active (or named) part once (Insert Part and other '
                     'links): its bodies stay as they are and it opens without the references dialog; it then no '
                     'longer follows its source. A checkpoint first; the answer proves no body changed (faces, '
                     'box, volume) or refuses with BREAK_CHANGED_GEOMETRY and the restore. insert_features=true '
                     'also inserts the source features and rebuilds the whole tree (it hung a 1260-feature part): '
                     'only with confirm_insert_features=true. Does not save.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "document_path": {"type": "string", "description": "Absolute path of the part. Default: the active "
                                                                "document"},
             "insert_features": {"type": "boolean", "default": False},
             "confirm_insert_features": {"type": "boolean", "default": False},
             "checkpoint": {"type": "boolean", "default": True}}}),
    Tool(name="session_lease",
         description='A lease of the SolidWorks session for one session of the client (voluntary): acquire with a '
                     'label gives a token; while another token holds it restart_solidworks and the automatic restart '
                     'before a build refuse (SESSION_LEASED) and get_executor_status shows session_owner. renew keeps '
                     'it (ttl_sec, default 3600), release ends it; it also ends when its server process is gone.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "action": {"type": "string", "enum": ["status", "acquire", "renew", "release"], "default": "status"},
             "label": {"type": "string", "maxLength": 80},
             "ttl_sec": {"type": "number", "minimum": 60, "maximum": 14400, "default": 3600},
             "token": {"type": "string"},
             "force": {"type": "boolean", "default": False,
                       "description": "Take or end a lease another session holds (ask the user first)"}}}),
    Tool(name="server_memory",
         description='Memory of the MCP server process itself (not SolidWorks): private MB, object types, and with '
                     'tracemalloc the lines that allocated most. start_tracing=true starts tracemalloc (it sees only '
                     'later allocations; SOLIDWORKS_MCP_TRACEMALLOC=1 starts it with the server).',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "start_tracing": {"type": "boolean", "default": False},
             "stop_tracing": {"type": "boolean", "default": False},
             "top": {"type": "integer", "minimum": 1, "maximum": 50, "default": 12},
             "object_types": {"type": "boolean", "default": True}}}),
    Tool(name="register_helpers",
         description='Register helper Python files that every execute_python runs first, in the namespace of the '
                     'script, like exec of the file. Each is compiled once and again only when the file changes, '
                     'and tracebacks name its lines. The list belongs to the server process: every session of it '
                     'runs the same helpers (script.helpers in an answer names them), and it is gone after a server '
                     'restart. replace=false adds to the list, clear=true (or paths=[]) empties it. COM-free.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "paths": {"type": "array", "maxItems": 16, "items": {"type": "string"},
                       "description": "Absolute .py paths, run in this order; required unless clear=true"},
             "replace": {"type": "boolean", "default": True, "description": "false adds to the registered files"},
             "clear": {"type": "boolean", "default": False,
                       "description": "Empty the list (some MCP clients drop an empty paths list)"}}}),
    Tool(name="reset_namespace",
         description='Drop the names that execute_python(namespace="session") keeps between calls (they are also '
                     'dropped when another document becomes active). COM-free.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {}}),
    Tool(name="feature_health",
         description='Health of the feature tree of the active (or named) part in one call: every feature with an '
                     'error or a warning (the What\'s Wrong list: code and code_name) and the solid bodies; a deleted '
                     'parent shows in its dependents at once, before any rebuild. About 0.1 s on 860 features. '
                     'healthy: no errors, missing references or warnings this server has not reported before '
                     '(new_warnings; the first report counts all), while warning_count counts all. bodies=true adds '
                     'the kernel check of every solid body (kernel_faults). On request: end_refs reads the end-condition references of extrudes "up to '
                     'body/surface/vertex" (slow: a rollback each, limited by end_refs_limit), sketch_relations '
                     'counts dangling sketch relations (12 s on 860 features), rebuild=true runs ForceRebuild3 '
                     'first. No feature changes; after rebuild or end_refs SolidWorks marks the part as changed '
                     '(document_dirty in the answer).',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"},
             "scope": {"type": "object", "additionalProperties": False,
                       "description": 'One of {"after": "<feature>"} (the features below it) or {"names": '
                                      '["<feature>", ...]}; omitted: the whole tree',
                       "properties": {"after": {"type": "string", "minLength": 1},
                                      "names": {"type": "array", "minItems": 1, "maxItems": 500,
                                                "items": {"type": "string", "minLength": 1}}}},
             "rebuild": {"type": "boolean", "default": False,
                         "description": "ForceRebuild3 before reading (What's Wrong dialogs stay closed)"},
             "bodies": {"type": "boolean", "default": False,
                        "description": "IBody2.Check3 of every solid body: kernel_faults [{body, count, codes}]"},
             "end_refs": {"type": "boolean", "default": False,
                          "description": "Check the references of extrudes up to a body, surface or vertex: each "
                                         "rolls back and rebuilds (10 s per extrude on an 860-feature part)"},
             "end_refs_limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 8,
                                "description": "At most this many extrudes are read, the last of the scope "
                                               "first; the rest are listed in end_refs_not_checked"},
             "sketch_relations": {"type": "boolean", "default": False,
                                  "description": "Count dangling relations of every sketch"}}}),
    Tool(name="delete_features",
         description='Delete exactly the named features of a part (and the sketches only they use), nothing else. '
                     'Every feature that depends on them is listed first (would_break) and refuses the call '
                     '(DELETE_CASCADE_REFUSED, nothing changed) unless allow_cascade=true, which keeps those '
                     'dependents in the tree with errors; to delete them as well, name them. dry_run=true only '
                     'reports. A checkpoint is taken first; if SolidWorks deletes anything else the part is '
                     'restored from it (DELETE_UNEXPECTED_LOSS). The answer has the health of the tree and an undo '
                     'call; the part is not saved.',
         inputSchema={"type": "object", "additionalProperties": False, "required": ["names"], "properties": {
             "names": {"type": "array", "minItems": 1, "maxItems": 200, "uniqueItems": True,
                       "items": {"type": "string", "minLength": 1}, "description": "Feature names to delete"},
             "dry_run": {"type": "boolean", "default": False, "description": "Report the plan, change nothing"},
             "allow_cascade": {"type": "boolean", "default": False,
                               "description": "Delete even though dependents stay broken"},
             "delete_absorbed": {"type": "boolean", "default": True,
                                 "description": "Also delete the sketches the features absorbed, unless another "
                                                "feature uses them"},
             "checkpoint": {"type": "boolean", "default": True,
                            "description": "Copy the part to a checkpoint first (restore_checkpoint undoes)"},
             "colour_rules": {"type": "string", "enum": ["changed", "all", "defer"], "default": "changed",
                              "description": "Kept colour rules afterwards: the bodies the deletion changed, every "
                                             "face, or none until save_document"},
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"}}}),
    Tool(name="suppress_features",
         description='Suppress or unsuppress features of a part in one call. Suppressing a feature suppresses what '
                     'depends on it (also_changed); unsuppressing brings back the named features only, unless '
                     'dependents=true. Bodies that come back get their names again (SolidWorks gives them default '
                     'names). A checkpoint is taken first; the answer has the bodies changed, the health of the tree '
                     'with new problems named and an undo call; the part is not saved.',
         inputSchema={"type": "object", "additionalProperties": False, "required": ["names"], "properties": {
             "names": {"type": "array", "minItems": 1, "maxItems": 200, "uniqueItems": True,
                       "items": {"type": "string", "minLength": 1}, "description": "Feature names"},
             "state": {"type": "string", "enum": ["suppressed", "unsuppressed"], "default": "suppressed"},
             "dependents": {"type": "boolean", "default": False,
                            "description": "Unsuppress: what was suppressed with them comes back too"},
             "checkpoint": {"type": "boolean", "default": True,
                            "description": "Copy the part to a checkpoint first (restore_checkpoint undoes)"},
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"}}}),
    Tool(name="set_sketch_plane",
         description='Put a sketch onto another plane (Front, Top, Right or a plane name): the fix for a sketch whose '
                     'plane is gone. By default the geometry must stay: when a body changes (volume beyond 1e-5 of '
                     'it, faces or box) the sketch goes back onto its plane, or the part back to the checkpoint, '
                     'and the answer is GEOMETRY_CHANGED with the differences; keep_geometry=false moves it on '
                     'purpose. The answer has the bodies, the health of the tree and an undo call; not saved.',
         inputSchema={"type": "object", "additionalProperties": False, "required": ["sketch", "plane"],
                      "properties": {
             "sketch": {"type": "string", "minLength": 1, "description": "Name of the sketch"},
             "plane": {"type": "string", "minLength": 1, "description": "Front, Top, Right or a plane name"},
             "keep_geometry": {"type": "boolean", "default": True,
                               "description": "Undo the change when a body changes"},
             "checkpoint": {"type": "boolean", "default": True,
                            "description": "Copy the part to a checkpoint first (restore_checkpoint undoes)"},
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"}}}),
    Tool(name="group_features",
         description='Put features of a part into a feature tree folder (made when missing). Features that follow '
                     'one another are grouped where they are; others are moved in, keeping their order (SolidWorks '
                     'refuses a move before a feature they depend on: not_moved). A sketch absorbed by a feature goes '
                     'with it. The geometry must stay: a move that changes a body is undone from the checkpoint '
                     '(GEOMETRY_CHANGED). The answer lists the members; not saved.',
         inputSchema={"type": "object", "additionalProperties": False, "required": ["names", "folder"],
                      "properties": {
             "names": {"type": "array", "minItems": 1, "maxItems": 200, "uniqueItems": True,
                       "items": {"type": "string", "minLength": 1}, "description": "Feature names"},
             "folder": {"type": "string", "minLength": 1, "description": "Name of the folder"},
             "checkpoint": {"type": "boolean", "default": True,
                            "description": "Copy the part to a checkpoint first (restore_checkpoint undoes)"},
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"}}}),
    Tool(name="reorder_feature",
         description='Move one feature in the tree of a part: before or after another feature, into a folder (at its '
                     'start), to the top or the end. SolidWorks refuses a move before a feature it depends on '
                     '(REFUSED, nothing moves); a sketch absorbed by a feature moves with it. The answer has the '
                     'bodies the move changed (keep_geometry=true undoes such a move), the health of the tree and an '
                     'undo call; not saved.',
         inputSchema={"type": "object", "additionalProperties": False, "required": ["name"], "properties": {
             "name": {"type": "string", "minLength": 1, "description": "The feature to move"},
             "target": {"type": "string", "description": "The feature or folder of before, after and folder"},
             "where": {"type": "string", "enum": ["before", "after", "folder", "top", "end"], "default": "after"},
             "keep_geometry": {"type": "boolean", "default": False,
                               "description": "Undo the move when a body changes"},
             "checkpoint": {"type": "boolean", "default": True,
                            "description": "Copy the part to a checkpoint first (restore_checkpoint undoes)"},
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"}}}),
    Tool(name="rollback_to",
         description='Move the rollback bar of a part before a feature, or back to the end ("end"). Features made '
                     'while the bar is up go in at the bar. The answer has the bodies as they are at the bar, the '
                     'health of the tree and the call that moves the bar back to the end.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "feature": {"type": "string", "minLength": 1, "default": "end",
                         "description": "The bar goes before this feature; end: to the end of the tree"},
             "checkpoint": {"type": "boolean", "default": True,
                            "description": "Copy the part to a checkpoint first (restore_checkpoint undoes)"},
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"}}}),
    Tool(name="apply_colour_rules",
         description='Colour the faces of a part again by the rules it keeps (set_face_colors keep=true), after the '
                     'appearance of its shape program: faces a cut, split line or rebuild made new get their colour '
                     'back. execute_python that changes the tree, delete_features and shape edits do this by '
                     'themselves. Does not save.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "document_path": {"type": "string", "description": "Absolute path of the part; it is activated or "
                                                                "opened. Default: the active document"}}}),
    Tool(name="list_colour_rules",
         description='The colour rules a part keeps (set_face_colors keep=true), in the order they are applied.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "document_path": {"type": "string", "description": "Absolute path of the part. Default: the active "
                                                                "document"}}}),
    Tool(name="clear_colour_rules",
         description='Remove colour rules a part keeps: those with the given labels, or all of them. The faces keep '
                     'their colours; the part is not saved.',
         inputSchema={"type": "object", "additionalProperties": False, "required": [], "properties": {
             "labels": {"type": "array", "minItems": 1, "maxItems": 256, "items": {"type": "string"},
                        "description": "Labels of the rules to remove; omitted: all"},
             "document_path": {"type": "string", "description": "Absolute path of the part. Default: the active "
                                                                "document"}}}),
    Tool(name="restart_solidworks",
         description='Verified SolidWorks restart. Use it after SOLIDWORKS_MEMORY_HIGH (get_executor_status: memory), and for a quarantined session whose MCP owner exited (owner_alive=false), then reconcile_session(operation_id). Lists open documents and refuses when any is unsaved, unless save_unsaved=true (saves the ones with a file first; a failed save stops the restart) or discard_unsaved=true; then exits SolidWorks, waits for the process to end, starts it and reconnects. The documents with a file open again in order, silently, the active one active again, listed with their revisions (reopen=false: none). Takes minutes: collect with wait_operation. While a call hangs (stuck_suspected; CAD_SESSION_BUSY): force=true ends SolidWorks by PID outside the queue once it has gone min_stuck_sec (300) without progress and its window does not answer, a dialog holds it or it used no CPU (NOT_STUCK with the numbers otherwise), frees the queue and opens the saved documents again; unsaved changes are lost.',
         inputSchema=_object("Restart request", {
             "discard_unsaved": {"type": "boolean", "default": False,
                                 "description": "Close unsaved documents without saving and end an unresponsive process"},
             "save_unsaved": {"type": "boolean", "default": False,
                              "description": "Save every unsaved document that has a file, in place and silently, "
                                             "before the restart; one never saved still needs discard_unsaved"},
             "reopen": {"type": "boolean", "default": True,
                        "description": "Open the documents that have a file again afterwards (a discarded one as last saved)"},
             "force": {"type": "boolean", "default": False,
                       "description": "End a SolidWorks that hangs, outside the queue (the signs are checked)"},
             "unconditional": {"type": "boolean", "default": False,
                               "description": "With force=true and discard_unsaved=true: end it without the check"},
             "min_stuck_sec": {"type": "number", "minimum": 30, "maximum": 7200, "default": 300,
                               "description": "With force=true: how long the running call must have gone without "
                                              "progress"},
             "lease_token": {"type": "string",
                             "description": "The token of session_lease when this session holds the lease"}})),
    Tool(name="image_to_sketch",
         description='Convert raster line art or silhouettes into validated native sketch geometry. Use for an actual tracing task; choose trace/output modes and calibration explicitly. Deep backends require optional model weights; MODEL_WEIGHTS_MISSING or MODEL_WEIGHTS_INVALID explains how to install or repair them. Ordinary CAD remains available without weights. Analysis is isolated; CAD commit is transactional. Ordinary 3D references do not require tracing.',
         inputSchema=_object("Image vectorization", {
             "image_path": {"type": "string"}, "sketch_name": {"type": "string"},
             "plane": {"type": "string", "enum": ["Front", "Top", "Right"]},
             "unit": {"type": "string"},
             "image_mode": {"type": "string",
                            "enum": ["filled_silhouette", "technical_drawing",
                                     "line_drawing", "trace_as_is"]},
             "contour_selection": _object("ROI/topology selection"),
             "trace": _object("Explicit boundary selection policy", {
                 "backend": {"type": "string",
                             "enum": ["deep_matting", "sam2_vitmatte",
                                      "line_art", "deep_line_art",
                                      "dexined_teed", "classical"]},
                 "mode": {"type": "string",
                          "enum": ["outer_silhouette",
                                   "silhouette_with_holes",
                                   "all_region_boundaries",
                                   "guided_components",
                                   "stroke_centerlines", "stroke_edges",
                                   "all_visible_edges"]},
                 "edge_semantics": {"type": "string",
                                    "enum": ["physical_outer_ink_edge",
                                             "matte_alpha"]},
                 "component_policy": {"type": "string",
                                      "enum": ["largest_prompted", "largest",
                                               "all_above_min_area",
                                               "prompted_only"]},
                 "alpha_threshold": {"type": "number", "minimum": 0.05,
                                     "maximum": 0.95},
                 "background_threshold": {},
                 "min_area_px": {"type": "integer", "minimum": 1},
                 "max_components": {"type": "integer", "minimum": 1,
                                    "maximum": 64},
                 "roi_px": {"type": "array", "minItems": 4, "maxItems": 4,
                            "items": {"type": "number"}},
                 "box_px": {"type": "array", "minItems": 4, "maxItems": 4,
                            "items": {"type": "number"}},
                 "positive_points_px": _array("Positive [x,y] prompt points",
                                               {"type": "array",
                                                "items": {"type": "number"}}),
                 "negative_points_px": _array("Negative [x,y] prompt points",
                                               {"type": "array",
                                                "items": {"type": "number"}}),
                 "line_probability_threshold": {
                     "type": "number", "minimum": 0.05, "maximum": 0.95},
                 "dexined_threshold": {
                     "type": "number", "minimum": 0.05, "maximum": 0.95},
                 "teed_threshold": {
                     "type": "number", "minimum": 0.05, "maximum": 0.95},
                 "consensus_radius_px": {
                     "type": "number", "minimum": 0.5, "maximum": 8},
                 "path_consensus_radius_px": {
                     "type": "number", "minimum": 0.5, "maximum": 16},
                 "min_branch_length_px": {"type": "number", "minimum": 1},
                 "max_paths": {"type": "integer", "minimum": 1,
                               "maximum": 4096},
                 "stroke_threshold": {},
                 "stroke_edge_side": {
                     "type": "string",
                     "enum": ["outer_edge", "inner_edge", "both"]},
                 "edge_topology_source": {
                     "type": "string",
                     "enum": ["ink_centerline", "ensemble_ridge"]},
                 "trimap_radius_px": {"type": "integer", "minimum": 1}}),
             "calibration": _object("bbox/two-point/mm-per-pixel calibration"),
             "placement": _object("Named image anchor and model placement", {
                 "image_anchor": {
                     "type": "string", "enum": [
                         "silhouette_bottom_center",
                         "silhouette_bbox_center", "image_center",
                         "centroid", "pixel_point"],
                     "description": "pixel_point uses pixel_point [x, y]"},
                 "pixel_point": {"type": "array", "minItems": 2,
                                 "maxItems": 2,
                                 "items": {"type": "number"}},
                 "model_anchor": {"type": "array", "minItems": 2,
                                  "maxItems": 3,
                                  "items": {"type": "number"}},
                 "rotation_deg": {"type": "number"},
                 "mirror_x": {"type": "boolean"},
                 "mirror_y": {"type": "boolean"}}),
             "geometry": _object("Legacy alias for approximation controls"),
             "approximation": _object("Primitive fitting controls", {
                 "preset": {"type": "string",
                            "enum": ["coarse", "balanced", "fine", "ultra"]},
                 "prefer": {"type": "array",
                            "items": {"type": "string",
                                      "enum": ["line", "arc", "circle", "spline"]}},
                 "max_error_mm": {"type": "number", "exclusiveMinimum": 0},
                 "max_entities": {"type": "integer", "minimum": 1},
                 "min_feature_mm": {"type": "number", "exclusiveMinimum": 0},
                 "min_segment_length_mm": {"type": "number",
                                           "exclusiveMinimum": 0},
                 "target_segment_length_mm": {"type": "number",
                                              "exclusiveMinimum": 0},
                 "max_segment_length_mm": {"type": "number",
                                           "exclusiveMinimum": 0},
                 "corner_angle_deg": {"type": "number", "exclusiveMinimum": 0,
                                      "maximum": 180},
                 "max_spline_fit_points": {"type": "integer", "minimum": 4,
                                           "maximum": 256},
                 "spline_fit_tolerance_ratio": {"type": "number",
                                                "minimum": 0.05,
                                                "maximum": 1},
                 "simplification_tolerance_mm": {"type": "number",
                                                 "exclusiveMinimum": 0},
                 "max_total_fit_points": {"type": "integer", "minimum": 4,
                                          "maximum": 10000},
                 "max_total_control_points": {"type": "integer", "minimum": 4,
                                              "maximum": 10000},
                 "max_control_points_per_spline": {
                     "type": "integer", "minimum": 4, "maximum": 512,
                     "description": (
                         "Hard per-B-spline COM safety cap; default 64")},
                 "explicit_spline_tolerance_mm": {
                     "type": "number", "exclusiveMinimum": 0,
                     "description": (
                         "Maximum symmetric error when materializing free-form "
                         "curves as deterministic explicit NURBS; default is "
                         "0.8 * max_error_mm and never exceeds max_error_mm")},
                 "curve_strategy": {"type": "string",
                                    "enum": ["auto", "periodic_bspline",
                                             "hybrid_primitives"]},
                 "entity_complexity_weight": {"type": "number",
                                              "exclusiveMinimum": 0},
                 "smoothing": {"type": "number", "minimum": 0, "maximum": 1},
                 "output_mode": {"type": "string",
                                 "enum": ["locked_trace", "minimal_parametric",
                                          "reference_spline",
                                          "construction_reference"]}}),
             "validation": _object("IoU/Hausdorff/topology gates"),
             "commit": _object("Confidence/checkpoint/rollback policy"),
             "debug": _object("Overlay/vector artifact policy"),
             "models": _object("Optional local SAM/ViTMatte model IDs"),
             "require_orthographic": {
                 "type": "boolean", "default": False,
                 "description": (
                     "Reject implicit perspective tracing unless projection.mode "
                     "is orthographic or homography")},
             "projection": _object(
                 "Explicit orthographic/perspective policy", {
                     "mode": {"type": "string",
                              "enum": ["orthographic", "homography",
                                       "trace_as_is"]},
                     "source_quad_px": {
                         "type": "array", "minItems": 4, "maxItems": 4,
                         "items": {"type": "array", "minItems": 2,
                                   "maxItems": 2,
                                   "items": {"type": "number"}}},
                     "output_size_px": {
                         "type": "array", "minItems": 2, "maxItems": 2,
                         "items": {"type": "integer", "minimum": 64,
                                   "maximum": 16384}},
                     "confidence_cap": {"type": "number", "minimum": 0,
                                        "maximum": 1}}),
             "idempotency_key": {"type": "string"}},
             ["image_path", "sketch_name", "calibration"])),
    Tool(name="export_sketch_geometry",
         description="Export true CAD primitives, stable IDs, transforms, topology, "
                     "relations and compact summary; full geometry goes to a file "
                     "unless inline mode is explicitly requested.",
         inputSchema=_object("Sketch geometry export", {
             "sketch_name": {"type": "string"},
             "coordinate_system": {"type": "string"}, "unit": {"type": "string"},
             "include": _object("construction/relations/dimensions/topology"),
             "output": _object("summary_and_file/compact/inline output")},
             ["sketch_name"])),
    Tool(name="render_sketch_svg",
         description="Render one or more exported sketches to layered, parse-verified "
                     "SVG while preserving line/circle/arc/spline entity identities.",
         inputSchema=_object("SVG render", {
             "sketch_names": {"type": "array", "items": {"type": "string"}},
             "path": {"type": "string"}, "view": _object("viewBox/unit/padding"),
             "style": _object("Layer/entity colors")}, ["sketch_names", "path"])),
    Tool(name="compare_sketches",
         description="Compare two sketches directly as vector geometry with symmetric "
                     "distances and entity-linked error ranking.",
         inputSchema=_object("Sketch comparison", {
             "reference_sketch": {"type": "string"},
             "candidate_sketch": {"type": "string"},
             "tolerance": _object("mean/p95/max/sample tolerances"),
             "unit": {"type": "string"}, "report_path": {"type": "string"}},
             ["reference_sketch", "candidate_sketch"])),
    Tool(name="compare_sketch_to_reference",
         description='Compare actual CAD contours with a calibrated image/mask without automatic best-fit. Returns symmetric errors, per-entity attribution and overlays. CAD export runs on STA; raster metrics run in an isolated worker.',
         inputSchema=_object("Sketch/reference comparison", {
             "sketch_name": {"type": "string"},
             "reference_image": {"type": "string"},
             "transform": _object("saved calibration or explicit pixel-to-sketch matrix"),
             "tolerance": _object("draft/balanced/strict profile, explicit mean_mm, "
                                  "p95_mm, max_mm, min_iou/min_line_support, sampling"),
             "outputs": _object("overlay/png_preview, svg_overlay and report paths"),
             "contour_selection": _object("Reference segmentation"),
             "image_mode": {"type": "string"}},
             ["sketch_name", "reference_image"])),
    Tool(name="compare_sketch_to_image",
         description="Alias of compare_sketch_to_reference for image-focused workflows.",
         inputSchema=_object("Sketch/image comparison", {
             "sketch_name": {"type": "string"}, "image_path": {"type": "string"},
             "transform": _object("Calibration transform"),
             "tolerance": _object("Quality profile and explicit metric thresholds"),
             "outputs": _object("PNG/SVG/report artifacts")},
             ["sketch_name", "image_path"])),
    Tool(name="create_revolved_body",
         description='Create and verify a separate revolved body from an explicit parametric sketch/axis with checkpoint and save. Use for profiles with arcs or splines; model.revolve covers polyline profiles, open or closed (rings, bushings).',
         inputSchema=_object("Revolved body", {
             "sketch": _object("create_parametric_sketch args"),
             "revolve": _object("revolve_boss args"),
             "body_name": {"type": "string"}, "feature_name": {"type": "string"},
             "checkpoint": {"type": "boolean"}, "save_path": {"type": "string"},
             "allow_unsaved_document": {"type": "boolean"},
             "idempotency_key": {"type": "string"}},
             ["sketch", "revolve", "body_name"])),
    Tool(name="create_swept_member",
         description='Create a checked sweep from a new/existing path and circular, elliptical or custom profile. Validates path and profile contact; uses a native circle sketch on SW2026. For ordinary round members use model.tube or model.variable_tube. In execute_python, sweep_checked(kind, path, diameter= | profile=) sweeps or cuts along a path sketch with the same native sweep and checks the result against the path (model_api_lookup python_build).',
         inputSchema=_object("Swept member", {
             "path_sketch": {"type": "string"},
             "path": _object("Optional create_parametric_sketch path args"),
             "profile": _object("circle/ellipse/custom profile", {
                 "type": {"type": "string", "enum": [
                     "circle", "ellipse", "custom", "sketch"]},
                 "diameter": {"type": "number"},
                 "radius": {"type": "number"},
                 "major_radius": {"type": "number"},
                 "minor_radius": {"type": "number"},
                 "plane": {"type": "string"},
                 "center": {"type": "array", "items": {"type": "number"}},
                 "rotation_deg": {"type": "number"},
                 "sketch_name": {"type": "string"},
                 "sketch": _object("Explicit create_parametric_sketch profile"),
                 "max_radius": {"type": "number"},
                 "bend_radius_factor": {"type": "number"},
                 "contact_tolerance": {"type": "number"},
                 "advanced_smoothing": {"type": "boolean"}}),
             "body_name": {"type": "string"}, "feature_name": {"type": "string"},
             "merge": {"type": "boolean"}, "min_bend_radius": {"type": "number"},
             "allow_sharp_corners": {"type": "boolean"},
             "checkpoint": {"type": "boolean"},
             "save_path": {"type": "string"},
             "allow_unsaved_document": {"type": "boolean"},
             "idempotency_key": {"type": "string"},
             "unit": {"type": "string"}, "auto_verify": {"type": "boolean"}},
             ["profile", "body_name"])),
    Tool(name="create_multibody_insert",
         description='Create an insert and scoped host pocket from explicit profiles with clearance verification and rollback. Useful for planar profile fits in a hand-built part. An insert cut out of the host itself (its top the host surface, the floor at a depth, a sheet or a plane) is the execute_python helper insert_and_pocket (model_api_lookup python_build). In a shape program start from a template (model_api_lookup: template:inlay, template:pin_socket, template:curved_inlay); model.surface_patch handles supported curved skins.',
         inputSchema=_object("Multibody insert", {
             "insert_sketch": _object("Insert profile"),
             "insert_extrude": _object("Insert boss"),
             "host_body": {"type": "string"}, "insert_body": {"type": "string"},
             "clearance": {"type": "number"},
             "clearance_tolerance": {"type": "number"},
             "pocket_sketch": _object("Optional explicit pocket profile"),
             "pocket_cut": _object("Scoped cut args"),
             "checkpoint": {"type": "boolean"},
             "save_path": {"type": "string"},
             "allow_unsaved_document": {"type": "boolean"},
             "idempotency_key": {"type": "string"}},
             ["insert_sketch", "insert_extrude", "host_body",
              "insert_body", "clearance"])),
    Tool(name="create_semantic_primitive",
         description="Create a reusable named CAD pattern (revolved_shell, tubular_member, "
                     "capsule_profile, clearance_insert, uniform_shell, symmetric_pair, "
                     "linear_feature_array, circular_feature_array).",
         inputSchema=_object("Semantic primitive", {
             "kind": {"type": "string"}, "parameters": _object("Pattern parameters")},
             ["kind", "parameters"])),
    Tool(name="export_bundle",
         description='Export selected bodies to explicit SLDPRT/STEP/STL destinations with rebuild, structural checks, hashes and atomic rollback. Supports expert destination/overwrite workflows; export_model is the stricter new-directory shape delivery route.',
         inputSchema=_object("Export bundle", {
             "sldprt_path": {"type": "string"}, "step_path": {"type": "string"},
             "stl_directory": {"type": "string"},
             "bodies": {"type": "array", "items": {"type": "string"}},
             "naming": _object("Body-to-filename mapping"),
             "stl": _object("STL quality, deviation_mm, angle_tolerance_deg, "
                            "binary, and preserve_origin settings"),
             "report": {"type": "boolean"}, "overwrite": {"type": "boolean"},
             "unit": {"type": "string"}},
             ["sldprt_path", "step_path", "stl_directory"])),
    Tool(name="compare_body_silhouette_to_image",
         description='Compare selected native body mesh silhouettes with a calibrated image transform. Returns symmetric deviations and overlays; native capture and raster comparison use separate bounded workers. Best-fit alignment and screenshot segmentation are diagnostic opt-ins. For the ordinary likeness check of a whole model use compare_reference(source="native"): one call, no transform; this tool remains for a subset of bodies, line drawings and an explicit affine transform.',
         inputSchema=_object("Body silhouette comparison", {
             "reference_image": {"type": "string"},
             "screenshot_path": {"type": "string"},
             "orientation": {"type": "string", "enum": [
                 "front", "back", "right", "left", "top", "bottom"]},
             "bodies": {"type": "array", "items": {"type": "string"}},
             "candidate_source": {"type": "string", "default": "native_mesh",
                                  "enum": ["native_mesh",
                                           "screenshot_segmentation"]},
             "mesh": _object("Native mesh quality, deviation_mm, "
                             "angle_tolerance_deg and max_triangles settings"),
             "reference_mode": {"type": "string", "default": "filled_silhouette",
                                "enum": ["filled_silhouette",
                                         "technical_drawing", "line_drawing",
                                         "trace_as_is"]},
             "contour_selection": _object("Reference ROI/topology selection"),
             "transform": _object("native_mesh model-mm-to-reference-pixel 3x3 affine "
                                  "matrix and required reference mm_per_pixel; "
                                  "allow_bbox_fit is diagnostic"),
             "tolerance": _object("draft/balanced/strict IoU, Hausdorff and "
                                  "segmentation-confidence thresholds"),
             "outputs": _object("Overlay/report paths")},
             ["reference_image", "screenshot_path"])),
    Tool(name="sync_model_graph",
         description='Diff and apply a whitelisted expert operation DAG transactionally. Retained for operation graphs beyond shape constructors; execute_model_code owns ordinary shape dependencies.',
         inputSchema=_object("Declarative model graph", {
             "graph_id": {"type": "string"}, "nodes": _array("DAG nodes"),
             "mode": {"type": "string", "enum": ["plan", "apply"]},
             "invariants": _object("Graph invariants"),
             "save_path": {"type": "string"},
             "allow_unsaved_document": {"type": "boolean"}},
             ["graph_id", "nodes"])),
    Tool(name="present_model",
         description=(
             'Turntable presentation for screen recording: frames the model so it fills the viewport '
             'during the whole turn, gives it a 3D look (camera slightly above, SolidWorks perspective) '
             'and turns it about its vertical axis in small even steps. action=prepare shows the first '
             'frame only; start (default) frames and turns, reusing a prepared frame when nothing moved, '
             'so the recording does not jump; stop answers at once, also while a turn runs, and ends it '
             'after the current frame, as does Esc pressed in SolidWorks; restore returns the view saved '
             'before the first presentation of the document. The speed is step_deg per delay_ms: the '
             'default 0.5 degrees every 33 ms (30 frames per second, the rate of screen recorders) turns '
             'once in about 24 s. A turn longer than the call answers RUNNING: collect it with '
             'wait_operation; other CAD calls answer CAD_SESSION_BUSY meanwhile. Only the view changes: '
             'geometry, display mode and the file stay as they are; planes and sketches stay hidden '
             'until restore.'),
         inputSchema={
             "type": "object", "description": "Turntable presentation", "additionalProperties": False,
             "required": [],
             "properties": {
                 "action": {"type": "string", "enum": ["start", "prepare", "stop", "restore"],
                            "default": "start"},
                 "document_path": {"type": "string",
                                   "description": "Saved part or assembly to present; it is activated or "
                                                  "opened first. Default: the active document"},
                 "degrees": {"type": "number", "exclusiveMinimum": 0, "maximum": 3600, "default": 360,
                             "description": "Total turn; 720 turns twice"},
                 "step_deg": {"type": "number", "minimum": 0.05, "maximum": 10, "default": 0.5,
                              "description": "Angle per frame"},
                 "delay_ms": {"type": "number", "minimum": 0, "maximum": 1000, "default": 33,
                              "description": "Time from one frame to the next, drawing included (a frame "
                                             "usually takes 10-25 ms to draw). A slower "
                                             "frame is followed at once with the same step, so the turn "
                                             "takes longer; 0 draws as fast as SolidWorks can"},
                 "direction": {"type": "string", "enum": ["clockwise", "counterclockwise"],
                               "default": "clockwise",
                               "description": "Turn of the model seen from above; clockwise moves its front "
                                              "to the left of the screen"},
                 "start_yaw_deg": {"type": "number", "minimum": -3600, "maximum": 3600, "default": 25,
                                   "description": "Camera azimuth of the first frame: 0 is the front view "
                                                  "(from +Z when Y is up, from -Y when Z is up), 90 looks "
                                                  "from +X"},
                 "elevation_deg": {"type": "number", "minimum": -60, "maximum": 60, "default": 12,
                                   "description": "Camera height above the horizontal plane of the model; "
                                                  "negative looks from below"},
                 "perspective": {"type": "boolean", "default": True,
                                 "description": "SolidWorks perspective view; false keeps it orthographic"},
                 "perspective_distance": {"type": "number", "minimum": 1, "maximum": 50, "default": 3,
                                          "description": "Observer distance in object sizes as in "
                                                         "SolidWorks View > Display > Perspective (3 is its "
                                                         "default; larger is flatter)"},
                 "fill": {"type": "number", "minimum": 0.3, "maximum": 0.98, "default": 0.9,
                          "description": "Largest share of the viewport width or height the bounding boxes "
                                         "of the bodies take at any moment of the turn"},
                 "up_axis": {"type": "string", "enum": ["y", "z"], "default": "y",
                             "description": "Vertical axis of the model: y (this server's convention) or z "
                                            "(Z-up imports)"},
                 "pivot": {"type": "string", "enum": ["center", "origin"], "default": "center",
                           "description": "Turn axis through the centre of the visible bodies or through "
                                          "the model origin"},
                 "pivot_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
                              "description": "A point of the turn axis [x, y, z] in model mm instead of "
                                             "pivot, e.g. the axis of a main body when parts stick out to "
                                             "one side; its height along the axis is ignored"},
                 "hold_before_sec": {"type": "number", "minimum": 0, "maximum": 30, "default": 2,
                                     "description": "Still first frame before the turn"},
                 "hold_after_sec": {"type": "number", "minimum": 0, "maximum": 30, "default": 2,
                                    "description": "Still last frame after the turn"},
                 "hide_helpers": {"type": "boolean", "default": True,
                                  "description": "Hide planes, sketches, axes and origins; restore shows "
                                                 "them again"}}}),
]


NEW_TOOL_NAMES = {tool.name for tool in NEW_TOOLS}

MUTATING_TOOLS = {
    "create_new_part", "create_new_assembly", "open_document", "save_document",
    "close_document", "create_sketch", "create_sketch_on_face", "draw_line",
    "draw_circle", "draw_rectangle", "draw_arc", "draw_polygon", "sketch_contour",
    "extrude_sketch", "cut_extrude", "advanced_extrude", "advanced_cut",
    "fillet_edges", "chamfer_edges", "revolve_boss", "shell", "reference_plane",
    "reference_axis", "linear_pattern", "circular_pattern", "mirror_feature",
    "delete_feature", "rename_feature", "show_body", "hide_body", "rename_body",
    "set_body_transparency", "set_body_color", "set_face_colors", "set_units", "execute_python",
    "execute_python_async", "fix_freeze_bar", "close_sketch", "export_file",
} | (NEW_TOOL_NAMES - {"analyze_sketch_dof", "get_session_metrics",
                       "get_capabilities", "export_sketch_geometry",
                       "render_sketch_svg", "compare_sketches",
                       "compare_sketch_to_reference", "compare_sketch_to_image",
                       "compare_body_silhouette_to_image"})
MUTATING_TOOLS -= {"get_model_context", "model_api_lookup", "measure_reference", "compare_reference",
                   "inspect_model", "compare_mesh", "section_reference", "probe_reference", "probe_model",
                   # Camera only: no receipt, no document snapshot, never saved.
                   "present_model",
                   # A checkpoint is a copy beside the part; the part itself is not changed.
                   "create_checkpoint", "list_checkpoints",
                   # Reads the tree; rebuild=true recomputes it without changing a definition.
                   "feature_health",
                   # Reads the external references of a part.
                   "list_external_references",
                   # Memory of the server process; no document is touched.
                   "server_memory",
                   # A lease record beside the executor journal; no document is touched.
                   "session_lease",
                   # Server-side state of execute_python only; no document is touched.
                   "register_helpers", "reset_namespace",
                   # Reads the colour rules a part keeps.
                   "list_colour_rules"}

FIRST_GEOMETRY_TOOLS = {
    "create_sketch", "create_sketch_on_face", "sketch_contour",
    "create_parametric_sketch", "image_to_sketch", "create_revolved_body",
    "create_multibody_insert", "create_semantic_primitive",
    "advanced_extrude", "advanced_cut", "revolve_boss", "create_swept_member",
}


def augment_tool_schemas(tools):
    for tool in tools:
        if tool.name in SHAPE_TOOL_NAMES:
            continue
        if tool.name not in MUTATING_TOOLS:
            continue
        properties = tool.inputSchema.setdefault("properties", {})
        if tool.name != "execute_python":
            # execute_python reads none of these three; its describe no longer shows them.
            properties.setdefault("allow_unsaved_document", {
                "type": "boolean", "default": False,
                "description": "Explicitly allow first geometry in an unsaved document"})
            properties.setdefault("save_path", {
                "type": "string",
                "description": "Save unsaved document before first geometry"})
            properties.setdefault("budget", {
                "type": "object", "additionalProperties": True,
                "description": "Stop-loss limits"})
        properties.setdefault("ui_guard", {
            "type": "object", "additionalProperties": True,
            "description": "Watchdog and known-dialog policy"})
        properties.setdefault("recovery", {
            "type": "object", "additionalProperties": True,
            "description": "Finite recovery policy; auto retry is capped at one"})
    return tools


def dispatch_new_tool(automation, name: str, arguments: Dict[str, Any]):
    method = getattr(automation, name)
    signature = inspect.signature(method)
    arguments = dict(arguments or {})
    presentation = {}
    if name in SHAPE_TOOL_NAMES:
        # Presentation options shape the answer; they never reach the service.
        options = (('verbose', 'detail', 'components') if name == 'get_model_context' else
                   ('verbose', 'bodies') if name == 'inspect_model' else ('verbose',))
        presentation = {key: arguments.pop(key) for key in options if key in arguments}
        if presentation.get('detail', 'summary') not in {'summary', 'full', 'revision'}:
            return automation._error("INVALID_ARGUMENT", "detail must be summary, full or revision")
        if name == 'get_model_context' and presentation.get('detail') == 'revision':
            # The revision without the exact extents of every body. The Claude desktop bridge
            # fills in every declared default (include_source=false, check_edit_compatibility=false): those are no
            # request (6.45.0rc8 through MCP refused them).
            extra = sorted(key for key in set(arguments) - {'document_path'}
                           if arguments[key] not in (None, False, '', [], {}))
            if extra:
                return automation._error("INVALID_ARGUMENT", "detail=revision takes document_path only",
                                         details={"unknown": extra})
            return automation.model_revision(document_path=arguments.get('document_path'))
        unknown = sorted(set(arguments or {}) - set(signature.parameters))
        if unknown:
            return automation._error(
                "INVALID_ARGUMENT", "Unknown shape tool arguments",
                details={"unknown": unknown})
    accepted = {key: value for key, value in (arguments or {}).items()
                if key in signature.parameters}
    result = method(**accepted)
    if name in SHAPE_TOOL_NAMES and not presentation.get('verbose'):
        from .shape_responses import compact_response
        result = compact_response(name, presentation, result)
    return result
