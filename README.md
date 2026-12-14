# SolidworksMCP

[![Watch the modeling comparison](https://i.ytimg.com/vi/Kvxh_MFXEXc/maxresdefault.jpg)](https://www.youtube.com/watch?v=Kvxh_MFXEXc)

[Watch the modeling comparison](https://www.youtube.com/watch?v=Kvxh_MFXEXc)

## Overview

From a short description, reference images or a reference 3D mesh to **native,
editable SOLIDWORKS models**. The server gives an AI agent a modeling workflow,
**[a companion agent SKILL](skills/solidworks-mcp/SKILL.md)** and measured checks
from the first draft to the final delivery.

### 1. Build complete parametric models

Describe the model in a compact Python shape program. Preview its proportions
before building, then create named solids, native features and equations in
SOLIDWORKS. Keep dimensions as parameters so the saved model can evolve.

### 2. Edit with confidence

Change parameters or patch just the intended part of the program. Failed edits
restore the saved model; revert takes you back to an earlier state. Long
operations report progress, and completed results survive an MCP reconnect.

### 3. Deliver a result you can check

Compare the built model with reference images or a scanned mesh, measure fits
and inspect native body health. Export SLDPRT, STEP and per-body STL with
validation results and file hashes. See exactly what passed and what still needs
checking.

## What's new since 6.33

- **Assemblies.** Read an assembly and place, move, fix and check its components; split
  a multibody part into part files and an assembly; describe an assembly as a short
  program with ports, mates, subassemblies, patterns, mirrors and motion checks; drive
  its parts top down from shared parameters or a master skeleton part; make
  subassemblies flexible; deliver it as STEP, an STL per part and 3MF.
- **Scripts for parts without a shape program.** `execute_python` runs script files
  with arguments in a session namespace, shows its output while it runs and can take a
  checkpoint first. Helpers build and measure features, bodies, planes, sketches,
  curves, surfaces, fillets and chamfers, and every answer says what the script
  changed, also after a failure.
- **Checked operations.** `extrude_checked`, `sweep_checked`, `revolve_checked` and
  `loft_checked` build a feature, check it against what was asked (volume, rays, the
  bodies it may change), delete a wrong result and say why nothing was built;
  `insert_and_pocket` cuts an insert and its pocket with a clearance for multi-colour
  3D printing.
- **A safer feature tree.** Checkpoints of a part, `feature_health`, `delete_features`
  without a cascade and no What's Wrong dialog in the way; commands that suppress,
  move a sketch to another plane, group, reorder and roll back, each with a checkpoint,
  a body comparison and an undo call. The skill keeps each detail in a folder of the
  tree and adds guidance for functional and printed parts.
- **More in shape programs.** Planes, outlines with arcs and splines, curves on a live
  surface and extrudes with end conditions, draft and scope; boundary, loft, planar and
  offset surfaces, knit, thicken and cut with a surface; zones of faces and trimmed
  sheets; one-line recipes for a recess, an inlay, a raised strip, a facet and a groove.
- **Inspection in numbers.** `probe_model` measures the built part or its draft (height
  maps, sections, rays, the difference to a reference); curvature and smoothness of
  faces; overhangs and undercuts for printing; interference of every pair of bodies,
  insertion paths and kernel faults.
- **Import and export.** STEP, IGES and Parasolid files open as new parts with a
  diagnosis of their bodies; STL meshes come from the tessellation of SOLIDWORKS
  itself, so exports run several times faster; parts of more than 64 bodies and whole
  assemblies are delivered.
- **Faster on large parts.** Scripts run inside one SOLIDWORKS command scope (COM calls
  more than ten times faster), the feature tree is read up to 35 times faster, rays against
  many bodies about 70 times faster, colour rules read and repaint only the bodies
  concerned, and after a small change only the changed bodies are measured again.
- **Session reliability.** Documents open silently without the external references
  dialog, a voluntary session lease keeps restarts away from a long job,
  `restart_solidworks` can save the unsaved documents first or end a hung SOLIDWORKS
  outside the queue, and a session journal that cannot be written no longer
  quarantines the session. The automatic restart before a build follows the machine:
  half the physical memory (4–24 GB) instead of a fixed 10 GB, so smaller machines
  restart earlier and larger ones later.

[Full release notes](CHANGELOG.md)

## Why the companion skill matters

**The skill is a core part of the modeling experience.** The MCP server provides
CAD tools; the [solidworks-mcp skill](skills/solidworks-mcp/SKILL.md) gives the
agent the workflow and practical SOLIDWORKS knowledge to use them together.

It guides the agent through planning parametric geometry, checking proportions
in a fast draft, building native solids, making focused edits and verifying the
result before export. Tool selection, reusable joint patterns, recovery steps
and known limitations are included, so you can focus your prompt on the model
you want instead of explaining the CAD process each time.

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
- [`delete_features`](docs/tools.md#delete_features) — Delete exactly the named features; a dependent refuses the call instead of a silent cascade.
- [`suppress_features`](docs/tools.md#suppress_features) — Suppress or unsuppress features and report what changed with them.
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

## Built with SolidworksMCP

![Bender built as native SOLIDWORKS solids](docs/assets/bender/appearance-hero.png)

**Bender, 150 mm.** A compact program builds the visor, convex eyes, curved teeth,
access door, limbs and hands as native solids. Front and side comparisons measure
the result against the approved references.

| Detailed character | Glue assembly |
|---|---|
| 24 healthy native bodies | Nine separate bodies with locating joints |
| Every sampled silhouette level within 1.5 mm | Recorded height change preserves the 0.25 mm joint gaps |
| Native views and comparison overlays | Validated SLDPRT, STEP and nine STL exports |

## Start modeling

[Install the server](docs/setup.md) and the included
[solidworks-mcp skill](skills/solidworks-mcp/SKILL.md), then connect your MCP client
to SOLIDWORKS. The skill guides the agent through drafting, building, editing,
verification and export.

**No model weights are needed for ordinary CAD work.** Download this project as
a ZIP or clone it normally. For image vectorization, install the
[optional weights](docs/setup.md#optional-vectorization-models) separately.

Start with `get_model_context` and `model_api_lookup(topic="all")`. A first shape
program can be as small as:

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
| Read test coverage and remaining limits | [Validation](docs/validation.md) |
| Follow the release history | [Changelog](CHANGELOG.md) |

## License

[MIT](LICENSE). Optional model notices: [LICENSES.md](solidworks_mcp/models/lineart/LICENSES.md).
