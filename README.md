# SolidworksMCP

[![Watch the modeling comparison](https://i.ytimg.com/vi/Kvxh_MFXEXc/maxresdefault.jpg)](https://www.youtube.com/watch?v=Kvxh_MFXEXc)

[Watch the modeling comparison](https://www.youtube.com/watch?v=Kvxh_MFXEXc)

## Overview

From a short description, reference images or a reference 3D mesh to **native,
editable SOLIDWORKS models**. The server gives an AI agent a modeling workflow,
**[a companion agent SKILL](skills/solidworks-mcp/SKILL.md)** and measured checks
from the first draft to the final delivery.

## What it does

- **Shape programs, draft first.** A part is a short Python program with named
  parameters. A draft predicts its extents and silhouettes in about a second,
  without SOLIDWORKS; one build then creates named solids, native features and
  equations. An edit patches the program or changes parameters, a failed edit
  restores the saved model, and revert undoes the last edit; an edit drafts again only
  the components it changed and builds every new or rebuilt component at its place in
  the feature tree. Printed details are one line each: pipes with bends,
  coils, round and 60-degree threads (or a cosmetic thread), brick and tile relief,
  striped multi-colour inlays and pockets shaped by the footprint of another part.
- **Scripts for parts without a program.** A part built by hand, imported or grown
  past its program is changed by `execute_python` scripts: files with arguments, a
  session namespace, output while they run and a checkpoint first if asked. Scripts
  run inside one SOLIDWORKS command scope, which makes COM calls more than ten times
  faster; their helpers build and measure features, bodies, planes, sketches, curves
  and surfaces, and every answer, after a failure too, says what the script changed.
- **Checked operations.** `extrude_checked`, `sweep_checked`, `revolve_checked` and
  `loft_checked` build a feature, compare it with what was asked (volume, rays, the
  bodies it may change), delete a wrong result and say why nothing was built;
  `insert_and_pocket` cuts an insert and its pocket with a clearance for multi-colour
  printing.
- **Surfaces, edges and fillets.** Boundary, loft, planar, offset and fill surfaces;
  knit, thicken, trim, extend and cut with a surface; zones of faces and trimmed
  sheets. `edges()` finds edges by face loop, convexity or tangent chain; a fillet
  takes a radius at every vertex and is measured, and a fillet or chamfer that
  cannot be built names the largest size that can.
- **Feature tree folders.** A shape program declares its folders and subfolders
  (`model.folder('Body')`, `'Wheels/Front'`): create makes them and every edit keeps
  them, so a detail stays in its folder however the program changes. In a part
  without a program `group_features` puts the features of a detail into a folder;
  `get_feature_status`, `delete_features` and `suppress_features` treat a folder as a
  folder, and deleting one keeps its features. Suppress, reorder, roll
  back or move a sketch to another plane, each with a checkpoint, a body comparison
  and an undo call; `delete_features` refuses a cascade.
- **Assemblies.** Assembly programs declare parts, ports and mates (each checked and
  rolled back when it fails), subassemblies, patterns, mirrors and checks of clearance,
  motion, insertion and tool access; parts follow shared parameters, shared geometry or a
  skeleton part top down. Scripts place, move,
  fix and mate the components of any open assembly. Overlaps name their pairs of
  bodies, signed hinge ranges become angle limit mates, and bought parts imported as
  meshes are measured by their mesh; an edit that moves one that no check measures says
  so. `asm.pocket` cuts the footprint of one part into another and cuts it again when
  that part changes or moves. Joints of bodies inside one part are swept too. A
  multibody part splits into part files and an assembly in place, and an assembly is
  delivered as STEP, one STL per part and 3MF.
- **Inspection and verification.** `probe_model` measures the part or its draft:
  rays, height maps, sections and the difference to a reference mesh.
  `inspect_model` checks body health, fits, the interference of every pair of bodies
  or components, printability (overhangs, undercuts, thin walls), curvature and
  smoothness. `compare_reference` and `compare_mesh` measure a part, an assembly or
  several parts against reference images or a 3D mesh (touching bodies read as the one
  skin a mesh has); `probe_reference` also reads GLB scenes.
- **Import and export.** STEP, IGES and Parasolid files open as new parts (an
  assembly STEP as an assembly) with a diagnosis of their bodies; STL, 3MF, OBJ and
  PLY meshes are cleaned and imported without dialogs. `export_model` delivers SLDPRT,
  STEP, STL from the SOLIDWORKS tessellation and 3MF with a manifest of checks and
  file hashes, also for parts of more than 64 bodies and for assemblies, and print
  files: STL in print orientation and a checked Bambu Studio project with plates by
  colour, multi-colour groups on AMS plates and options on plates of their own; an
  assembly prints body by body, and shades of one colour share a filament.
- **Session reliability.** Documents open silently, without the external references
  dialog. Long calls report progress, and their results survive an MCP reconnect. Several
  sessions share one SOLIDWORKS in a queue, and a session lease keeps the others away from
  a long job; `restart_solidworks` saves the
  unsaved documents first or ends a hung SOLIDWORKS outside the queue, and the call
  it leaves behind touches nothing. Before a build, SOLIDWORKS is restarted when it
  holds more than half the physical memory (4–24 GB) and at most one document is
  open.

### New in 6.46.0rc68

- **Large models, several times faster.** Checking every pair of parts in an assembly of
  40 components takes 2 minutes instead of 35, and 6 seconds when repeated; an edit of a
  hull of 929 features takes half the time. A program may have 1024 components, twice as
  many as before.
- **Mechanisms.** The checks answer whether a part can be put in, a screwdriver reaches
  its screw or a wire goes through, and which positions of two joints are free. Changed
  parts are tried in their assembly before they are built.
- **Shared geometry and new shapes.** Several parts take common geometry from one file, so
  both sides of a joint follow the same drawing. Channels, sweeps, tori, holes square to a
  curved face, and lofts and revolves of free outlines are one line each.
- **Failed builds are not lost.** What was built stays, and the build goes on from there
  after the program is corrected; states worth keeping are pinned in the history.
- **Pictures.** An assembly is shown exploded, cut, labelled or beside another version
  without changing it, and photographs and scanned drawings are laid on the model.
- **Print sets.** One folder of print files follows the parts and only what changed is
  written again; a slicer project tells which versions of the parts it holds.
- **Several sessions, one SOLIDWORKS.** Calls wait for each other in a queue instead of
  being refused, and one call may take up to 170 s in the Claude desktop app.

After the update restart every session of the server together: a part saved by this
version cannot be read by an older one.

[Full release notes](CHANGELOG.md)

## Why the companion skill matters

**The skill is a core part of the modeling experience.** The MCP server provides
CAD tools; the [solidworks-mcp skill](skills/solidworks-mcp/SKILL.md) gives the
agent the workflow and practical SOLIDWORKS knowledge to use them together.

It guides the agent through planning parametric geometry, checking proportions
in a fast draft, building native solids, making focused edits and verifying the
result before export. It also covers scripts for parts without a shape program,
assemblies, a feature tree with one folder per detail, and parts that have to
fit and print (FDM with a 0.4 mm nozzle unless told otherwise). Tool selection,
reusable joint patterns, recovery steps and known limitations are included, so
you can focus your prompt on the model you want instead of explaining the CAD
process each time.

**Install the skill alongside the server** to give your agent the modeling
guidance used throughout this project. [Read the skill](skills/solidworks-mcp/SKILL.md)
or [follow the installation steps](docs/setup.md#install-the-companion-skill).

[Get started](docs/setup.md) · [Install the skill](docs/setup.md#install-the-companion-skill) ·
[Modeling guide](docs/modeling-guide.md) · [All tools](docs/tools.md)

<details>
<summary><h2>Main tools</h2></summary>

- [`get_model_context`](docs/tools.md#get_model_context) — Read the active model, parameters, bodies and editable source.
- [`model_api_lookup`](docs/tools.md#model_api_lookup) — Find modeling commands, examples and ready-to-use joint templates.
- [`execute_model_code`](docs/tools.md#execute_model_code) — Preview, build, edit or revert a native parametric part or assembly.
- [`observe_model`](docs/tools.md#observe_model) — Capture native views, custom camera angles and close-ups.
- [`measure_reference`](docs/tools.md#measure_reference) — Measure dimensions and selected details in a reference image.
- [`compare_reference`](docs/tools.md#compare_reference) — Compare model proportions with a reference image or mesh and highlight deviations.
- [`compare_mesh`](docs/tools.md#compare_mesh) — Compare the built bodies with a reference 3D mesh: distances, clusters and shape findings.
- [`probe_reference`](docs/tools.md#probe_reference) — Measure a reference mesh: renders, sections, height maps, crease lines and fits.
- [`section_reference`](docs/tools.md#section_reference) — Compare one plane section of the bodies and the reference mesh.
- [`inspect_model`](docs/tools.md#inspect_model) — Check native geometry, dimensions, fits, printability, smoothness and assembly motion.
- [`probe_model`](docs/tools.md#probe_model) — Measure the built part or its draft: rays, height maps, sections and the difference to a reference mesh.
- [`export_model`](docs/tools.md#export_model) — Export a validated part or assembly as SLDPRT, STEP, STL and 3MF with a results manifest.

[And more.](docs/tools.md)

</details>

<details>
<summary><h2>Additional tools</h2></summary>

Discover and call these operations through [`expert_tools`](docs/tools.md#expert_tools).

- [`create_parametric_sketch`](docs/tools.md#create_parametric_sketch) — Build a sketch with named geometry, constraints, dimensions and equations.
- [`image_to_sketch`](docs/tools.md#image_to_sketch) — Trace raster drawings and silhouettes into validated sketch geometry.
- [`add_dimensions_batch`](docs/tools.md#add_dimensions_batch) — Add and verify multiple driving dimensions in one operation.
- [`analyze_sketch_dof`](docs/tools.md#analyze_sketch_dof) — Find missing constraints, free motions and conflicting sketch relations.
- [`create_sketch_on_face`](docs/tools.md#create_sketch_on_face) — Start a sketch directly on an existing body face.
- [`advanced_extrude`](docs/tools.md#advanced_extrude) — Create a verified extrusion with explicit start, end and body-merge conditions.
- [`advanced_cut`](docs/tools.md#advanced_cut) — Cut selected bodies with controlled depth, end conditions and scope.
- [`create_revolved_body`](docs/tools.md#create_revolved_body) — Revolve a parametric profile, including arcs and splines, into a separate body.
- [`create_swept_member`](docs/tools.md#create_swept_member) — Sweep a circular, elliptical or custom profile along a path.
- [`fillet_edges`](docs/tools.md#fillet_edges) — Round selected edges with a verified constant-radius fillet.
- [`chamfer_edges`](docs/tools.md#chamfer_edges) — Bevel selected edges by distance and angle.
- [`shell`](docs/tools.md#shell) — Hollow a body to a specified wall thickness, optionally removing faces.
- [`mirror_feature`](docs/tools.md#mirror_feature) — Mirror features or bodies across a plane or planar face.
- [`linear_pattern`](docs/tools.md#linear_pattern) — Repeat features along a direction at a defined spacing.
- [`circular_pattern`](docs/tools.md#circular_pattern) — Repeat features around an axis at a defined angle.
- [`reference_plane`](docs/tools.md#reference_plane) — Create a construction plane offset from an existing plane or face.
- [`feature_health`](docs/tools.md#feature_health) — List every feature with an error or a warning, and the solid bodies, in one call.
- [`delete_features`](docs/tools.md#delete_features) — Delete exactly the named features, or a folder and keep its features; a dependent refuses the call instead of a silent cascade.
- [`suppress_features`](docs/tools.md#suppress_features) — Suppress or unsuppress features and report what changed with them.
- [`group_features`](docs/tools.md#group_features) — Put features into a folder of the feature tree, keeping the geometry.
- [`reorder_feature`](docs/tools.md#reorder_feature) — Move a feature in the tree, into a folder, to the top or the end.
- [`rollback_to`](docs/tools.md#rollback_to) — Move the rollback bar before a feature or back to the end.
- [`set_sketch_plane`](docs/tools.md#set_sketch_plane) — Put a sketch onto another plane, keeping the geometry by default.
- [`create_multibody_insert`](docs/tools.md#create_multibody_insert) — Build a matching insert and host pocket with verified clearance.
- [`split_part_to_assembly`](docs/tools.md#split_part_to_assembly) — Turn a multibody part into part files and an assembly in the same place.
- [`check_clearance`](docs/tools.md#check_clearance) — Measure the gap or overlap between two named bodies.
- [`probe_section`](docs/tools.md#probe_section) — Sample a section of visible geometry with a radial set of rays.
- [`probe_rays`](docs/tools.md#probe_rays) — Locate the first visible surface hit along each ray in a batch.
- [`set_body_color`](docs/tools.md#set_body_color) — Change body color while preserving other material properties.
- [`set_face_colors`](docs/tools.md#set_face_colors) — Colour faces by component, body, feature, surface kind or region in one call.
- [`set_body_transparency`](docs/tools.md#set_body_transparency) — Adjust body transparency and verify the applied value.
- [`zoom_to`](docs/tools.md#zoom_to) — Focus the working view on selected bodies, a feature or a region.
- [`present_model`](docs/tools.md#present_model) — Turn the model in front of the camera for a screen recording, framed for the whole turn.
- [`open_document`](docs/tools.md#open_document) — Open an existing SOLIDWORKS document.
- [`save_document`](docs/tools.md#save_document) — Save the active document to its current or a specified path.
- [`import_file`](docs/tools.md#import_file) — Open a STEP, IGES or Parasolid file as a new part and diagnose its bodies.
- [`create_checkpoint`](docs/tools.md#create_checkpoint) — Copy a part to a checkpoint before risky work.
- [`restore_checkpoint`](docs/tools.md#restore_checkpoint) — Put a part back as it was at a checkpoint.
- [`run_transaction`](docs/tools.md#run_transaction) — Execute supported operations with checkpoints, checks and rollback.
- [`execute_cad_plan`](docs/tools.md#execute_cad_plan) — Run a bounded operation sequence with conditions and references to earlier results.
- [`execute_python`](docs/tools.md#execute_python) — Run Python scripts against the live SOLIDWORKS API with checked build helpers.
- [`register_helpers`](docs/tools.md#register_helpers) — Run your own helper files before every `execute_python` script.
- [`get_capabilities`](docs/tools.md#get_capabilities) — Check supported operations, export formats and optional vectorization readiness.
- [`restart_solidworks`](docs/tools.md#restart_solidworks) — Restart SOLIDWORKS with unsaved-document checks and verified reconnection.
- [`session_lease`](docs/tools.md#session_lease) — Keep restarts of a shared SOLIDWORKS session away from a long job.

[And more.](docs/tools.md#expert-index)

</details>

## Showcase

![Illustration: a car body, half rendered and half drawn as a surface grid](docs/assets/car-body-showcase.webp)

*Illustration.* How agents built a freeform car body through SolidworksMCP
(scripts, surfaces, checks and print preparation) is told in the
[case review](skills/solidworks-mcp/reference/freeform-projects.md#9-case-review-a-car-body).

## Start modeling

[Install the server](docs/setup.md) and the included
[solidworks-mcp skill](skills/solidworks-mcp/SKILL.md), then connect your MCP client
to SOLIDWORKS. The skill guides the agent through drafting, building, editing,
verification and export.

**No model weights are needed for ordinary CAD work.** Download this project as
a ZIP or clone it normally. For image vectorization, install the
[optional weights](docs/setup.md#optional-vectorization-models) separately.

Start with `get_model_context`, then read `model_api_lookup("cheatsheet")` and
`model_api_lookup("pitfalls")`. A first shape program can be as small as:

```python
Height = model.parameter("Height", 80)
model.revolve("Pedestal", [(0, 20), (Height / 4, 20), (Height, 8)])
```

Pass it to `execute_model_code` in `analyze` mode to preview, then `create` with a
new absolute `.SLDPRT` path to build. [Continue with the modeling guide](docs/modeling-guide.md).

Existing parts without a shape program are changed by `execute_python` scripts with
checked build helpers, and assemblies are described as short assembly programs:
see [parts without a shape program](docs/modeling-guide.md#parts-without-a-shape-program)
and [assemblies](docs/modeling-guide.md#assemblies).

## Explore

| You want to… | Open |
|---|---|
| Set up the server and companion skill | [Installation](docs/setup.md) |
| Learn the modeling and editing workflow | [Modeling guide](docs/modeling-guide.md) |
| Find any tool, its parameters or its replacement | [Complete tool reference](docs/tools.md) |
| Run the tests and read the known limits | [Testing and known limits](docs/validation.md) |
| Follow the release history | [Changelog](CHANGELOG.md) |

## License

[MIT](LICENSE). Optional model notices: [LICENSES.md](solidworks_mcp/models/lineart/LICENSES.md).
