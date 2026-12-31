# Shape-model delivery

Use `export_model(document_path, expected_revision, directory)` with a fresh
revision and a **new absolute directory**; `replace=true` atomically replaces a
directory that holds only an earlier `export_model` delivery (any other existing
directory is refused). Bodies are written as `stl/<BodyName>.stl`, so file names
do not change when a rebuild reorders the bodies. The source must be saved, clean,
rebuilt and have all 1–64 solid bodies visible; a part of more than 64 bodies needs
`max_bodies` (up to 1000, 6.46.0rc27: 70 bodies in 6.7 s). Optional `expected_bodies` guards
the exact body-name set. The tool preserves source bytes and publishes native
SLDPRT, STEP, one STL per body and a manifest only after structural acceptance.
Default tessellation deviation is 0.02 mm; choose a different value for a concrete
requirement, not as a response to every visual discrepancy. With the part open and
read before, a 46-body figure exports in about 28 s and a 29-body car in 17 s
(6.34.0rc1); the 6.33 per-facet reader took 157 s and 64 s. With a long-wait
client (Kiro, Claude Code) the call returns the result; through the desktop bridge
it answers `RUNNING` and `wait_operation` returns the result. The kernel and feature
check is cached per revision (`preflight_cache`: hit after
`inspect_model(precision="delivery")` of the same revision, partial after an edit
that left some bodies unchanged).

## How the STL is made

- **Writer.** One silent `SaveAs` of the whole part to a temporary 3MF: SolidWorks
  tessellates every visible body with the STL tolerances (`deviation_mm`, 10°) and
  writes each as its own mesh object in model coordinates. An object belongs to a
  body when its box fits the body's exact extents and its volume is within 2 %.
- **Fallback.** A body without a fitting object (identical bodies in one place,
  for example) is saved as STL from all its faces. Bodies are never selected
  themselves: a selected body lost faces or came out empty on SW2026.
- **Retries.** A mesh that fails the strict checks is written again from the faces
  with the same tolerances, with 0.6× the deviation and 7°, with the same deviation and
  20° (on a bend of 0.3 mm the 10° limit asks for facets of 0.01 mm, which SolidWorks
  folds over each other), with 1.6× and 12°, and with the same deviation and 30°; the
  export refuses the body only when all fail. `stl_attempts` in the manifest lists every
  attempt; a part of an exported assembly has `retessellated` with the settings that closed it.
- **Facets.** The 10° angle limit applies, so a mesh has up to three times the
  facets of 6.33 at the same deviation. SolidWorks rounds the deviation up to its
  own grid (0.02 mm reads 0.020015 mm); the manifest keeps the values read back.
- **Options and selection.** The STL and 3MF options (Tools > Options > Export)
  are journaled on disk before they change and restored afterwards; the user's
  selection is recorded and selected again, whatever the outcome.
- **Answer.** `stl_batch` (seconds of the 3MF, matched, unmatched and ambiguous
  bodies) and per file `stl_sec` and `retessellated`; per file in the manifest
  `tessellation.selection` is `batch` (from the 3MF) or `faces` with its reason.
  `inspect_model(precision="tessellation")` checks the same meshes before an
  export.

## What acceptance means

Export checks native kernel/feature health and true bounds, native file structure,
STEP units/body count, and STL closed oriented topology/bounds/volume. Read the
result and manifest acceptance fields. Successful export is not proof of:

- resemblance to references or all dimensions meeting the task;
- native parameter cycling after save/reopen;
- uniform mating gaps, wall thickness, mesh self-intersections or print-process
  readiness;
- Unity skeleton, weights or animation suitability.

Check only requirements relevant to the deliverable. `inspect_model` with
`precision="delivery"` supplies detailed native facts without screenshots;
`body_pairs` answers targeted fit questions. Each clearance criterion is
true/false/null. The global minimum distance does not establish a uniform local
clearance, and a positive surface distance can coexist with solid containment.

## Failed STL validation

Strict raw tessellation is the default (`mesh_cleanup="none"`). A body is refused
only after the retries above. A failure preserves the source and does not publish a
partial delivery. Optional
`diagnostics_directory` must also be a new absolute directory; it retains the raw
rejected mesh and bounded facet diagnostics separately from delivery.

For sub-resolution tessellation seams, explicit `mesh_cleanup="bounded"` offers
limited welding and local winding correction followed by the unchanged strict
validator on the written float32 STL:

- maximum vertex displacement 0.00006 mm;
- at most 10 collapsed facets and 64 winding corrections, with tighter
  count-relative limits;
- no hole filling, duplicate-facet deletion, general remeshing or native repair;
- cleanup rejects unresolved open/nonmanifold edges and multiple shells.
  Already-valid raw hollow meshes pass unchanged.

The delivery retains raw STL hashes and a facet/displacement audit. Files marked
`raw_stl_diagnostic` are evidence, not printable deliverables; use final `kind=stl`
entries. Do not repeatedly retry with weaker validation or claim geometric
repair. Read live `model_api_lookup(topic="delivery")` for the current contract.

## Expert formats and destinations

`export_bundle` remains available for selected bodies, explicit per-format paths
and intentional overwrite workflows. `export_file` supports additional native
formats. Their contracts differ from `export_model`; do not treat them as a way
to bypass a rejected shape delivery. See
[verification-and-export.md](verification-and-export.md) only for those workflows
or a requested calibrated comparison.
