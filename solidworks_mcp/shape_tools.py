"""Compact MCP surface for native shape programming."""

from mcp.types import Tool


def schema(properties, required=()):
    return {"type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False}


VERBOSE = {"type": "boolean", "default": False,
           "description": "Return the complete answer instead of the compact one"}

# Shapes of nested arrays are checked by the server (mesh_compare.transform_matrix).
REFERENCE_TRANSFORM = {
    "type": "object", "additionalProperties": False,
    "description": "Mesh to model mm (Y up): matrix (4x4 rows) or translate, rotate_deg [x,y,z] (extrinsic X, Y, Z), "
                   "scale (mm per unit); a Z-up mesh facing -Y: rotate_deg [-90,0,0]",
    "properties": {"matrix": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                   "translate": {"type": "array", "items": {"type": "number"}},
                   "rotate_deg": {"type": "array", "items": {"type": "number"}},
                   "scale": {"type": "number", "exclusiveMinimum": 0}}}
_BOX = {"type": "array", "minItems": 2, "maxItems": 2,
        "items": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}},
        "description": "[[min x, y, z], [max x, y, z]] in model mm"}
_VEC3 = {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}}
_PLAIN_BOX = {"type": "array", "items": {"type": "array", "items": {"type": "number"}}}
# Zones are one flat object (no oneOf: some MCP clients drop nested unions): set exactly one of
# bbox, cylinder, sphere, component or body. The server validates the inner shapes.
_ZONE_PROPERTIES = {"bbox": _PLAIN_BOX, "cylinder": {"type": "object"}, "sphere": {"type": "object"},
                    "component": {"type": "string"}, "body": {"type": "string"}, "label": {"type": "string"}}
_ZONE = {"type": "object", "additionalProperties": False, "properties": _ZONE_PROPERTIES,
         "description": "One of bbox [[x,y,z],[x,y,z]], cylinder {axis or direction, center, radius, from, to}, "
                        "sphere {center, radius}, component, body; label optional"}
_ACCEPT_ZONE = {"type": "object", "description": "A zone as in exclude plus max_mm and reason"}
# Nested camera and section objects are validated by the server; the schemas stay flat and short.
_CAMERAS = {"type": "array", "maxItems": 6, "items": {"type": "object"},
            "description": "Custom cameras {name, direction, up}: direction looks from the eye INTO the model "
                           "(front [0,0,-1], right [-1,0,0], front-left with the eye at -X [0.55,-0.22,-1]); "
                           "up defaults to [0,1,0]"}

SHAPE_TOOLS = [
    Tool(name="get_model_context",
         description='Start here: connect and read the active document, revision, parameters and bodies. Compact summary by default; components=[names] adds those component records, detail=full the whole map. include_source retrieves its editable program; check_edit_compatibility optionally checks unmanaged features. On a large multibody part a call after any change or save takes about a minute (exact extents of every body); a repeated call is fast.',
         inputSchema=schema({"document_path":{"type":"string","description":"Part to describe instead of the active one"},
             "include_source":{"type":"boolean","default":False},
             "source_path":{"type":"string",
                 "description":"Absolute file for the embedded program; the answer then carries source_path and source_sha256 instead of the text. A file with other text is refused"},
             "detail":{"type":"string","enum":["summary","full","revision"],"default":"summary",
                 "description":"full adds the complete component map and static API fields; revision answers the document, its revision and counts only, without the extents of every body"},
             "components":{"type":"array","minItems":1,"maxItems":32,"uniqueItems":True,"items":{"type":"string"},
                 "description":"Component names whose records are added to the summary"},
             "verbose":VERBOSE,
             "check_edit_compatibility":{"type":"boolean","default":False,
                 "description":"Native feature walk for unmanaged changes; does not certify every definition"}})),
    Tool(name="model_api_lookup",
         description="Look up shape constructor signatures, topics and examples; COM-free. Read 'cheatsheet' (3 KB) and 'pitfalls' first, then single topics; topic='all' returns the whole reference (about 135 KB). 'index' lists constructors and topics; also 'workflow', 'examples' (one snippet per constructor), 'templates' (vetted joints: peg and socket, inlay, hinge, collar), 'template:<name>' as code and 'python' (the helpers and traps of expert execute_python). An unknown topic answers did_you_mean.",
         inputSchema=schema({"topic": {"type": "string", "default": "index"}})),
    Tool(name="execute_model_code",
         description=(
             'Build or edit native solids from Python using the injected model. Analyze is COM-free: predicted '
             'extents of every body in milliseconds (draft_views adds silhouettes; component_count and '
             'remaining_components show the budget, topic limits), so check proportions before a native build '
             'that takes minutes; with document_path it previews the edit plan. Create saves a new part. Edit '
             'needs document_path and a fresh expected_revision plus patch (exact replacements, preferred), code '
             'or code_path, or only parameters; a failed edit restores the saved part. Revert undoes the last '
             'edit. Preview (components=[names]) builds only those components and their inputs in a temporary '
             'part: seconds instead of a full build. Create and edit return views. Read warnings in every answer '
             '(stable warning_id, new=true when the last revision lacked it; topic warnings): '
             'TUBE_BEND_TOO_TIGHT, SURFACE_PATCH_*, LOFT_STEEP_SECTIONS and COPLANAR_UNION_CONTACT predict a '
             'native failure; NATIVE_BODY_INVALID means export_model will refuse the body.'),
         inputSchema=schema({
             "code": {"type": "string", "maxLength": 150000},
             "code_path": {"type": "string",
                           "description": "Absolute UTF-8 program file read instead of code (exclusive with code and patch)"},
             "patch": {"type": "array", "minItems": 1, "maxItems": 64,
                       "description": "Ordered exact replacements in the embedded program; each old occurs exactly once",
                       "items": schema({"old": {"type": "string", "minLength": 1},
                                        "new": {"type": "string"}}, ["old", "new"])},
             "mode": {"type": "string", "enum": ["analyze", "create", "edit", "revert", "preview"], "default": "analyze",
                      "description": "revert restores the state before the last edit (up to three back, seconds); preview builds components and their inputs in a temporary unsaved part"},
             "components": {"type": "array", "minItems": 1, "maxItems": 16, "uniqueItems": True,
                            "items": {"type": "string"},
                            "description": "preview: components to build natively with their inputs"},
             "accept_warnings": {"type": "array", "maxItems": 256, "items": {"type": "object"},
                                 "description": "Known harmless warnings left out of the answer (listed in accepted_warnings): {warning_id} or {code, component, min_gap_mm, reason}"},
             "output_path": {"type": "string", "description": "New absolute .SLDPRT path; required for create"},
             "parameters": {"type": "object", "additionalProperties": {"type": "number"}},
             "observe": {"type": "boolean", "default": True,
                         "description": "Views after create/edit: true (front, right, isometric) or false (none, saves 30-60 s on a large part)"},
             "observe_views": {"type": "array", "minItems": 1, "maxItems": 6, "uniqueItems": True,
                               "items": {"type": "string", "enum": ["front", "back", "right", "left", "top", "bottom", "isometric"]},
                               "description": "Other standard views after create/edit, e.g. [\"front\"]"},
             "observe_cameras": {**_CAMERAS, "description": "Custom cameras after create/edit, as in observe_model"},
             "validation": {"type": "string", "enum": ["full", "fast"], "default": "full",
                            "description": "edit: fast checks only the bodies this edit changed (kernel health, exact extents); full checks all, use it before delivery"},
             "draft_views": {"type": "array", "minItems": 1, "maxItems": 6, "uniqueItems": True,
                             "items": {"type": "string", "enum": ["front", "back", "right", "left", "top", "bottom"]},
                             "description": "analyze only: COM-free silhouette images of the program in these views"},
             "draft_components": {"type": "array", "minItems": 1, "maxItems": 32, "uniqueItems": True,
                                  "items": {"type": "string"},
                                  "description": "analyze: predicted extents of these components too"},
             "draft_directory": {"type": "string", "description": "analyze: absolute directory for draft images"},
             "verbose": VERBOSE,
             "document_path": {"type": "string", "description": "Absolute saved part path; required for edit and revert, optional for analyze (edit plan)"},
             "expected_revision": {"type": "string", "description": "Fresh revision; required for edit and revert"},
         })),
    Tool(name="observe_model",
         description='Capture revision-bound native views at shared scale (default front, right, isometric; with cameras and no views, the cameras alone); restores the working camera afterward. components gives a close-up with context; cameras adds custom views; fit="content" crops empty margins; color_by="body" paints every body its own colour; highlight=[components] tints their faces (colours are restored). flat=true writes <directory>/<view>.png. sections adds targeted radial samples. return_images="inline" sends every frame at full size (hundreds of KB each): keep the default thumbnails and read the files you need.',
         inputSchema=schema({
             "directory": {"type": "string", "description": "Optional absolute image directory; defaults beside the part"},
             "document_path": {"type": "string", "description": "Absolute saved part path; an open document is activated, a closed one is opened"},
             "expected_revision": {"type": "string", "description": "Fresh revision from get_model_context or the last answer; \"current\" takes the revision the part has now"},
             "components": {"type": "array", "minItems": 1, "maxItems": 32, "uniqueItems": True,
                            "items": {"type": "string"}, "description": "Shape component names to frame; consumed components must be addressed through their result"},
             "bodies": {"type": "array", "minItems": 1, "maxItems": 256, "uniqueItems": True, "items": {"type": "string"},
                        "description": "Body names to frame, any part"},
             "sections": {"type": "array", "minItems": 1, "maxItems": 4,
                          "description": "Native radial samples (first outward hits) around center in the plane of normal, inside the single-body component",
                          "items": schema({
                              "component": {"type": "string"}, "center": _VEC3, "normal": _VEC3,
                              "samples": {"type": "integer", "minimum": 8, "maximum": 64, "default": 16},
                              "expected_radius": {"type": "number", "exclusiveMinimum": 0},
                              "tolerance_mm": {"type": "number", "exclusiveMinimum": 0},
                          }, ["component", "center", "normal"])},
             "views": {"type": "array", "maxItems": 6, "uniqueItems": True,
                       "description": "Standard views; default front, right, isometric when no cameras are given. "
                                      "Left out or [] with cameras: the cameras alone",
                       "items": {"type": "string", "enum": [
                           "front", "back", "right", "left", "top", "bottom", "isometric"]}},
             "cameras": {**_CAMERAS, "description": _CAMERAS["description"] + "; box_mm [[min],[max]] or fit (all | "
                                                                             "[bodies]) frames that camera, width its "
                                                                             "image; views and cameras together at most 6"},
             "display": {"type": "string", "enum": ["current", "shaded", "shaded_edges"], "default": "current",
                         "description": "Display mode of the frames; the user's mode is restored"},
             "fit": {"type": "string", "enum": ["model", "content"], "default": "model"},
             "color_by": {"type": "string", "enum": ["none", "body"], "default": "none"},
             "highlight": {"type": "array", "maxItems": 16, "items": {"type": "string"}},
             "flat": {"type": "boolean", "default": False,
                      "description": "Write <directory>/<view>.png directly; existing files are refused unless overwrite=true"},
             "overwrite": {"type": "boolean", "default": False, "description": "With flat=true, replace existing view files"},
             "width": {"type": "integer", "minimum": 256, "maximum": 2000, "default": 1000},
             "verbose": VERBOSE,
         }, ["document_path", "expected_revision"])),
    Tool(name="measure_reference",
         description='Measure visible image extents in explicit pixel ROIs; COM-free, no CAD entities. With calibration, expected_mm and tolerance_mm each query returns check {delta_mm, passed: true/false/null}: batch 5-10 landmarks per approved view before delivery. Mark occluded boundaries unknown. A query with color measures one coloured element inside the figure (eyes, teeth). Not needed to start the first volume; this is not semantic segmentation.',
         inputSchema=schema({
             "image_path": {"type": "string", "description": "Absolute local reference image path"},
             "projection": {"type": "string", "enum": ["front", "right", "top", "perspective", "unknown"], "default": "unknown"},
             "queries": {"type": "array", "minItems": 1, "maxItems": 12, "items": schema({
                 "id": {"type": "string", "minLength": 1, "maxLength": 80},
                 "kind": {"type": "string", "enum": ["bbox", "center", "aspect_ratio", "width_at_height", "depth_range"]},
                 "region": {"type": "array", "items": {"type": "integer", "minimum": 0}, "minItems": 4, "maxItems": 4,
                            "description": "[left,top,right,bottom] px, right/bottom exclusive"},
                 "y": {"type": "integer", "minimum": 0, "description": "Image row for width_at_height/depth_range"},
                 "visibility": {"type": "string", "enum": ["visible", "occluded", "unknown"], "default": "visible"},
                 "expected_mm": {"type": "object", "minProperties": 1, "additionalProperties": False,
                                 "description": "Model mm of this element (needs calibration)",
                                 "properties": {key: {"type": "number"} for key in ("width", "height", "center_x", "center_y")}},
                 "tolerance_mm": {"type": "number", "exclusiveMinimum": 0,
                                  "description": "Allowed deviation; without it passed is null"},
                 "color": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "integer", "minimum": 0, "maximum": 255},
                           "description": "Measure only pixels of this RGB colour (eye, teeth, outline)"},
                 "color_tolerance": {"type": "integer", "minimum": 4, "maximum": 120,
                                     "description": "Largest channel difference from color (default 30)"},
             }, ["id", "kind", "region"])},
             "calibration": schema({"pixel_distance": {"type": "number", "exclusiveMinimum": 0},
                                    "length_mm": {"type": "number", "exclusiveMinimum": 0},
                                    "origin_px": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"},
                                                  "description": "Pixel of the model origin (centers become model coordinates, Y up)"}},
                                   ["pixel_distance", "length_mm"]),
             "background": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "integer", "minimum": 0, "maximum": 255}},
             "threshold": {"type": "integer", "minimum": 9, "maximum": 246, "default": 32},
             "annotation_directory": {"type": "string", "description": "Optional absolute directory for annotated crop images"},
         }, ["image_path", "queries"])),
]

SHAPE_TOOLS.append(
    Tool(name="compare_reference",
         description='Compare the model silhouette with a reference image in seconds. The silhouette is drafted COM-free from code (before any native build) or from the saved part at document_path; source="native" uses the bodies as built and is the check before delivery. Returns IoU, size deltas, a level table of left/right extents in mm (worst first) and an overlay image; one call per approved orthographic view. image_path may also be a reference mesh (.stl/.obj/.ply) rendered in the view (transform places it). A silhouette misses everything inside it: compare_mesh checks details in 3D.',
         inputSchema=schema({
             "image_path": {"type": "string", "description": "Absolute reference image (uniform background) or mesh .stl/.obj/.ply"},
             "reference_mesh": {"type": "string", "description": "A reference mesh by the name compare_mesh uses (same as image_path)"},
             "transform": REFERENCE_TRANSFORM,
             "view": {"type": "string", "enum": ["front", "back", "right", "left", "top", "bottom"], "default": "front",
                      "description": "Orthographic view the reference shows"},
             "code": {"type": "string", "maxLength": 150000, "description": "Shape program to draft instead of document_path"},
             "document_path": {"type": "string", "description": "Saved part: its program is drafted, or with source=native its bodies measured"},
             "source": {"type": "string", "enum": ["draft", "native"], "default": "draft",
                        "description": "native: tessellation of the built bodies"},
             "parameters": {"type": "object", "additionalProperties": {"type": "number"}},
             "height_mm": {"type": "number", "exclusiveMinimum": 0,
                           "description": "Real reference height; default the model height (proportions only)"},
             "levels": {"type": "integer", "minimum": 4, "maximum": 64, "default": 24},
             "tolerance_mm": {"type": "number", "exclusiveMinimum": 0, "default": 1.5,
                              "description": "A level passes when the model matches within this distance"},
             "align": {"type": "string", "enum": ["bbox", "origin"], "default": "bbox",
                       "description": "origin: the reference centre is model X=0 (Z=0 for side views)"},
             "background": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "integer", "minimum": 0, "maximum": 255}},
             "threshold": {"type": "integer", "minimum": 9, "maximum": 246, "default": 32},
             "directory": {"type": "string", "description": "Absolute directory for the overlay image; defaults beside the part"},
         })))

_observation_properties = next(t for t in SHAPE_TOOLS if t.name=='observe_model').inputSchema['properties']
# One flat object instead of oneOf: set exactly one of body or component.
_body_ref = {'type': 'object', 'additionalProperties': False,
             'description': 'Exactly one of {"body": "<solid body name>"} or {"component": "<single-body component>"}',
             'properties': {'body': {'type': 'string', 'minLength': 1},
                            'component': {'type': 'string', 'minLength': 1}}}
SHAPE_TOOLS.extend([
    Tool(name='inspect_model', description='Measure native geometry without images or helper sketches. Only the requested checks come back; bodies=[names] (or no check at all) adds body facts. body_pairs checks fits (read each passed=true/false/null): zone limits a pair to a box, fit_check measures coaxial pin and hole faces (radial and end clearances), local_minima lists every separate near-contact place. interference={} checks every pair at once (overlaps, gaps below min_clearance_mm). precision=delivery adds exact bounds and kernel/feature health; precision=tessellation checks the STL of every body as export_model writes it. printability={} adds print checks: does the model stand on its base (centre of mass over the footprint), the thinnest wall and the overhangs that need support of every body. smoothness={} adds curvature, ripples and kinks of faces. On an assembly: interference and body_pairs of components, and motion={moving, axis, angles|travel} turns or slides components without moving the model (margin, first contact and its pair).',
         inputSchema=schema({
             'document_path':_observation_properties['document_path'],
             'expected_revision':_observation_properties['expected_revision'],
             'components': {**_observation_properties['components'], 'description': 'Shape component names'},
             'sections': {**_observation_properties['sections'], 'description': 'Radial samples as in observe_model'},
             'bodies': {'type': 'array', 'maxItems': 64, 'uniqueItems': True, 'items': {'type': 'string'},
                        'description': 'Body facts (box, volume, area, surface types, components) for these bodies'},
             'body_pairs': {'type': 'array', 'minItems': 1, 'maxItems': 32,
                 'description': 'e.g. [{"id":"pin","a":{"body":"Stand"},"b":{"body":"FootL"},"min_clearance_mm":0.2,"fit_check":true}]; relation and tri-state clearance_check.passed (UNKNOWN never certifies a gap)',
                 'items': schema({'id': {'type': 'string', 'minLength': 1, 'maxLength': 80},
                                  'a': _body_ref, 'b': _body_ref,
                                  'min_clearance_mm': {'type': 'number', 'minimum': 0},
                                  'max_clearance_mm': {'type': 'number', 'minimum': 0},
                                  'scale': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 100},
                                  'zone': _PLAIN_BOX,
                                  'fit_check': {'type': 'boolean', 'default': False},
                                  'local_minima': {'type': 'boolean', 'default': False}},
                                 ['id', 'a', 'b'])},
             'interference': {'type': 'object', 'additionalProperties': False,
                              'description': 'Every pair at once: {bodies (default all), min_clearance_mm (0.1), max_pairs (200)}; pairs with boxes farther apart are skipped',
                              'properties': {'bodies': {'type': 'array', 'maxItems': 200, 'items': {'type': 'string'}},
                                             'min_clearance_mm': {'type': 'number', 'minimum': 0, 'maximum': 100},
                                             'max_pairs': {'type': 'integer', 'minimum': 1, 'maximum': 400}}},
             'insertion': {'type': 'object', 'additionalProperties': False, 'required': ['body', 'host', 'direction'],
                           'description': 'Does body slide into host along direction (its way in): blocked_share and blocked_at',
                           'properties': {'body': {'type': 'string'}, 'host': {'type': 'string'},
                                          'direction': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number'}},
                                          'samples': {'type': 'integer', 'minimum': 50, 'maximum': 20000}}},
             'precision':{'type':'string','enum':['summary','delivery','tessellation'],'default':'summary',
                          'description':'tessellation: open, non-manifold, duplicate and degenerate facets with their places'},
             'printability': {'type': 'object', 'additionalProperties': False,
                              'description': '{} or {min_wall_mm (1.2), up (Y), contact_tolerance_mm (0: gap to the plate that still supports), scale (print mm per model mm), accept: [{body | component | bbox, min_mm, label}] places meant to be thin, overhang_deg (45: steepest overhang from the vertical printed without support)}',
                              'properties': {'min_wall_mm': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 50},
                                             'scale': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 100},
                                             'up': {'type': 'string', 'enum': ['X', 'Y', 'Z']},
                                             'contact_tolerance_mm': {'type': 'number', 'minimum': 0, 'maximum': 10},
                                             'overhang_deg': {'type': 'number', 'exclusiveMinimum': 0, 'exclusiveMaximum': 90},
                                             'accept': {'type': 'array', 'maxItems': 32, 'items': {'type': 'object'}}}},
             'smoothness': {'type': 'object', 'additionalProperties': False,
                            'description': '{} or {bodies: [names] (default all), grid (12: samples per side of a face), edges (true)}: curvature range and ripples of every curved face, and how neighbouring faces meet (corner, kink, tangent, smooth)',
                            'properties': {'bodies': {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}},
                                           'grid': {'type': 'integer', 'minimum': 2, 'maximum': 40},
                                           'edges': {'type': 'boolean'}}},
             'motion': {'type': 'object', 'additionalProperties': False, 'required': ['moving', 'axis'],
                        'description': 'Assembly: {moving: [components], axis: {component, feature} (axis or port) or {point, direction} mm, angles: [deg] or travel: [mm], min_clearance_mm, ignore: [[a, b]]}',
                        'properties': {'moving': {'type': 'array', 'minItems': 1, 'maxItems': 16, 'items': {'type': 'string'}},
                                       'axis': {'type': 'object'},
                                       'angles': {'type': 'array', 'minItems': 1, 'items': {'type': 'number'}},
                                       'travel': {'type': 'array', 'minItems': 1, 'items': {'type': 'number'}},
                                       'min_clearance_mm': {'type': 'number', 'minimum': 0, 'maximum': 100},
                                       'ignore': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'string'}}}}},
             'verbose':VERBOSE
         },['document_path','expected_revision'])),
    Tool(name='export_model', description='Publish checked SLDPRT, STEP, per-body STL (stl/<BodyName>.stl, stable across rebuilds) and manifest to a new directory from a saved clean part; replace=true republishes over its own earlier delivery. Preserves source; strict raw STL validation by default. Export success does not certify likeness, parameter cycling or print-process readiness.',
         inputSchema=schema({
             'document_path':_observation_properties['document_path'],
             'expected_revision':{'type':'string','description':'Fresh revision from get_model_context (detail="revision" is enough) or the last answer; a delivery is bound to an exact revision, so "current" is refused'},
             'directory':{'type':'string','description':'New absolute delivery directory, or with replace=true an earlier export_model delivery'},
             'verbose':VERBOSE,
             'replace':{'type':'boolean','default':False,
                 'description':'Atomically replace a directory holding only an earlier export_model delivery; any other is refused (OUTPUT_EXISTS)'},
             'expected_bodies':{'type':'array','minItems':1,'maxItems':1000,'uniqueItems':True,'items':{'type':'string'}},
             'max_bodies':{'type':'integer','minimum':1,'maximum':1000,'default':64,
                 'description':'Raise the body limit for a part of more than 64 bodies (every body is checked and written)'},
             'deviation_mm':{'type':'number','minimum':.001,'maximum':.1,'default':.02},
             'mesh_cleanup':{'type':'string','enum':['none','bounded'],'default':'none',
                 'description':'bounded: after strict validation fails, weld seams, fix local winding and drop duplicate or zero-area facets, only if the result is closed and manifold; never fills holes; raw STL and audit kept'},
             'appearance':{'type':'boolean','default':False,
                 'description':'Colours: STEP AP214 with face colours and model.3mf with colours and objects named after the bodies; system options are restored'},
             'diagnostics_directory':{'type':'string',
                 'description':'NEW absolute directory for the raw failed STL and facet diagnostics (default a new temporary folder); created only on mesh rejection'}
         },['document_path','expected_revision','directory'])),
])
SHAPE_TOOLS.extend([
    Tool(name='compare_mesh',
         description='Compare the built bodies with a reference 3D mesh (STL/OBJ/PLY) both ways in model mm: mean/p95/max distance and clusters beyond tolerance_mm (MODEL_OUTSIDE_REFERENCE, REFERENCE_NOT_COVERED), plus what distances hide: ORIENTATION (turned face), DETAIL_MISMATCH, SUBTOL_SYSTEMATIC, CREASE_SHIFT/MISSING/EXTRA with section profile rows; each names body and components. accept keeps intended differences out of max and clusters; baseline="last" says what improved or got worse. Everything in details_path; heat maps tint below tolerance. 15-40 s.',
         inputSchema=schema({
             'document_path': {'type': 'string', 'description': 'Absolute saved part path'},
             'expected_revision': {'type': 'string'},
             'reference_mesh': {'type': 'string', 'description': 'Absolute path of the reference mesh'},
             'transform': REFERENCE_TRANSFORM,
             'align': {'type': 'string', 'enum': ['none', 'translation'], 'default': 'none',
                       'description': 'translation fits the remaining shift (fitted_alignment)'},
             'tolerance_mm': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 50, 'default': 0.3},
             'bodies': {'type': 'array', 'items': {'type': 'string'}},
             'exclude': {'type': 'array', 'maxItems': 32, 'items': _ZONE,
                         'description': 'Zones left out on both surfaces, e.g. [{"bbox": [[-21,140,-27],[21,218,27]]}]'},
             'include': {'type': 'array', 'maxItems': 32, 'items': {**_ZONE, 'description': 'As in exclude'},
                         'description': 'Compare only inside these zones'},
             'accept': {'type': 'array', 'maxItems': 32, 'items': _ACCEPT_ZONE,
                        'description': 'Intended differences, e.g. [{"component": "WaistBore", "max_mm": 12, "reason": "joint"}]'},
             'metrics': {'type': 'array', 'items': {'type': 'string', 'enum': ['distance', 'normal', 'subtolerance', 'creases']}},
             'normal_threshold_deg': {'type': 'number', 'minimum': 0.5, 'maximum': 60, 'default': 8},
             'crease_angle_deg': {'type': 'number', 'minimum': 5, 'maximum': 150, 'default': 25},
             'crease_step_mm': {'type': 'number', 'minimum': 0.2, 'maximum': 20},
             'sections': {'type': 'object',
                          'description': 'Station table in details_path: {axis, from, to, step} or {axis, offsets}, optional zone, window_mm, min_turn_deg'},
             'baseline': {'type': 'string', 'description': '"last" or an earlier details_path'},
             'feature_images': {'type': 'array', 'items': {'type': 'string', 'enum': ['normal', 'creases']}},
             'visible_only': {'type': 'boolean', 'default': False},
             'ignore_interfaces': {'type': 'boolean', 'default': False, 'description': 'Leave out contacts between model bodies'},
             'views': {'type': 'array', 'items': {'type': 'string', 'enum': ['front', 'back', 'right', 'left', 'top', 'bottom']},
                       'description': 'Heat map views (default front, right, top; [] none)'},
             'directory': {'type': 'string'},
             'sample_spacing_mm': {'type': 'number', 'minimum': 0.05, 'maximum': 10,
                                   'description': 'Default 0.35, finer on small parts'},
             'max_clusters': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 20},
             'verbose': VERBOSE,
         }, ['document_path', 'reference_mesh'])),
    Tool(name='section_reference',
         description='Cut the built bodies and a reference 3D mesh with one plane in model coordinates: segment counts, how far each section is from the other (mean, max and where) and an overlay image (blue reference, red model).',
         inputSchema=schema({
             'document_path': {'type': 'string', 'description': 'Absolute saved part path'},
             'expected_revision': {'type': 'string', 'description': 'Optional fresh revision'},
             'reference_mesh': {'type': 'string', 'description': 'Absolute path of the reference mesh'},
             'transform': REFERENCE_TRANSFORM,
             'plane': {'type': 'object', 'additionalProperties': False,
                       'properties': {'axis': {'type': 'string', 'enum': ['X', 'Y', 'Z']},
                                      'offset_mm': {'type': 'number', 'default': 0},
                                      'origin': _VEC3, 'normal': _VEC3},
                       'description': '{axis, offset_mm} or {origin, normal}, e.g. {"axis": "Y", "offset_mm": 190}'},
             'zone': {**_PLAIN_BOX, 'description': 'Cut both sections to this box and frame on it'},
             'bodies': {'type': 'array', 'minItems': 1, 'maxItems': 64, 'uniqueItems': True, 'items': {'type': 'string'}},
             'directory': {'type': 'string'},
             'verbose': VERBOSE,
         }, ['document_path', 'reference_mesh', 'plane'])),
])
SHAPE_TOOLS.append(
    Tool(name='probe_reference',
         description='Measure the reference mesh itself, COM-free. mode: render (shaded views and cameras, zone close-up; with document_path the model beside it), sections (per station creases with turn, straight runs with slope, crossings), height_map (zone and direction: heights, slopes, base plane, RECESS/BUMP with extent and depth, values at points), feature_lines (crease lines: length, turn, convex or valley), fit (plane/sphere/cylinder/cone/torus in a zone: parameters, rms, best), components, symmetry. Model mm after transform.',
         inputSchema=schema({
             'reference_mesh': {'type': 'string', 'description': 'Absolute path of the reference mesh'},
             'mode': {'type': 'string', 'enum': ['render', 'sections', 'height_map', 'feature_lines', 'fit',
                                                 'components', 'symmetry', 'outermost_part_map']},
             'transform': REFERENCE_TRANSFORM,
             'meshes': {'type': 'array', 'maxItems': 16, 'items': {'type': 'object'},
                        'description': 'More parts [{path, label, transform}]: one reference; outermost_part_map labels'},
             'frame': {'type': 'object', 'description': 'height_map, outermost_part_map: {origin,u,v,w} as probe_model'},
             'box': {'type': 'array', 'items': {'type': 'number'}, 'description': 'With frame: [a0,a1,b0,b1]'},
             'zone': {**_PLAIN_BOX, 'description': '[[min x,y,z],[max x,y,z]]; required for height_map and fit'},
             'views': {'type': 'array', 'items': {'type': 'string', 'enum': [
                 'front', 'back', 'right', 'left', 'top', 'bottom', 'isometric', 'iso_front_left', 'iso_front_right']}},
             'cameras': _CAMERAS,
             'size': {'type': 'integer', 'minimum': 256, 'maximum': 1600, 'default': 900},
             'sections': {'type': 'object',
                          'description': '{axis, from, to, step} or {axis, offsets}; optional window_mm, min_turn_deg, at {"x": [0]} (crossings), polylines, polyline_tolerance_mm, max_runs'},
             'direction': {'type': 'string', 'enum': ['+X', '-X', '+Y', '-Y', '+Z', '-Z'], 'default': '+Z'},
             'step_mm': {'type': 'number'},
             'points': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}},
                        'description': 'height_map: in-plane points to read'},
             'threshold_mm': {'type': 'number', 'description': 'height_map: recess/bump depth; default scales with the zone'},
             'base': {'type': 'string', 'enum': ['plane', 'quadratic'], 'default': 'plane',
                      'description': 'height_map: quadratic for a curved face'},
             'crease_angle_deg': {'type': 'number', 'minimum': 5, 'maximum': 150, 'default': 25},
             'max_lines': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 20},
             'fit': {'type': 'array', 'items': {'type': 'string', 'enum': ['plane', 'sphere', 'cylinder', 'cone', 'torus']}},
             'inlier_mm': {'type': 'number'},
             'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 30},
             'axes': {'type': 'array', 'items': {'type': 'string', 'enum': ['X', 'Y', 'Z']}},
             'image': {'type': 'boolean', 'description': 'Also return an image (render always does)'},
             'directory': {'type': 'string'},
             'document_path': {'type': 'string', 'description': 'render: part drawn beside the reference'},
             'expected_revision': {'type': 'string'},
             'bodies': {'type': 'array', 'items': {'type': 'string'}},
         }, ['reference_mesh', 'mode'])))

SHAPE_TOOLS.append(
    Tool(name='probe_model',
         description='Measure the built part read-only in a frame of your own (source="draft": the drafted program, COM-free). mode: rays (hits, body, component); height_map (rays from origin + a*u + b*v along w: depths, base plane, RECESS/BUMP, values at points, npz, image); sections (polylines per body in a plane: outer loops, holes, areas); diff_reference (model and reference mesh height maps in one frame: difference stats, regions beyond tolerance_mm, image).',
         inputSchema=schema({
             'mode': {'type': 'string', 'enum': ['rays', 'height_map', 'sections', 'diff_reference']},
             'document_path': _observation_properties['document_path'],
             'expected_revision': {'type': 'string'},
             'source': {'type': 'string', 'enum': ['native', 'draft'], 'default': 'native'},
             'code': {'type': 'string', 'maxLength': 150000, 'description': 'draft: a program instead of document_path'},
             'parameters': {'type': 'object', 'additionalProperties': {'type': 'number'}},
             'rays': {'type': 'array', 'minItems': 1, 'maxItems': 1000, 'items': {'type': 'object'},
                      'description': '[{"origin": [x,y,z], "direction": [x,y,z]}]'},
             'hits': {'type': 'string', 'enum': ['first', 'all'], 'default': 'first'},
             'frame': {'type': 'object', 'additionalProperties': False,
                       'properties': {'origin': _VEC3, 'u': _VEC3, 'v': _VEC3, 'w': _VEC3},
                       'description': 'w defaults to u x v; the plane in front of the surfaces'},
             'box': {'type': 'array', 'minItems': 4, 'maxItems': 4, 'items': {'type': 'number'},
                     'description': '[a0, a1, b0, b1] mm along u, v (sections: the window in the plane)'},
             'step_mm': {'type': 'number', 'exclusiveMinimum': 0},
             'points': {'type': 'array', 'maxItems': 64, 'items': {'type': 'array', 'items': {'type': 'number'}}},
             'threshold_mm': {'type': 'number', 'exclusiveMinimum': 0},
             'base': {'type': 'string', 'enum': ['plane', 'quadratic'], 'default': 'plane',
                      'description': 'height_map: quadratic for a curved face'},
             'plane': {'type': 'object', 'additionalProperties': False,
                       'properties': {'axis': {'type': 'string', 'enum': ['X', 'Y', 'Z']},
                                      'offset_mm': {'type': 'number', 'default': 0},
                                      'origin': _VEC3, 'normal': _VEC3}},
             'reference_mesh': {'type': 'string'},
             'transform': REFERENCE_TRANSFORM,
             'tolerance_mm': {'type': 'number', 'exclusiveMinimum': 0, 'default': 0.1},
             'bodies': {'type': 'array', 'minItems': 1, 'maxItems': 64, 'uniqueItems': True,
                        'items': {'type': 'string'}},
             'image': {'type': 'boolean', 'default': True},
             'directory': {'type': 'string'},
         }, ['mode'])))

SHAPE_TOOL_NAMES = {tool.name for tool in SHAPE_TOOLS}

for _tool in SHAPE_TOOLS:
    if _tool.name == 'model_api_lookup':
        _tool.description += ' The limits topic gives numerical component, execution and draft budgets.'
