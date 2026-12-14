# Large freeform and reverse-engineering projects

Read this when a freeform product (a vehicle body, a housing of blended B-spline faces) is rebuilt from a reference
mesh and photos, the part grows past ~100 features or ~10 bodies, and most of the work runs through `execute_python`.
Skip it for prismatic parts and for anything a shape program covers. Every section stands alone: read the one you
need.

## Contents

1. [Decide what is true before modelling](#1-decide-what-is-true-before-modelling)
2. [Base surfaces: a curve network, not a fit](#2-base-surfaces-a-curve-network-not-a-fit)
3. [Details: local features at the end of the tree](#3-details-local-features-at-the-end-of-the-tree)
4. [Reading the reference in a local frame](#4-reading-the-reference-in-a-local-frame)
5. [Recipes that held up](#5-recipes-that-held-up)
6. [Fragile constructs: do not](#6-fragile-constructs-do-not)
7. [Verification loop](#7-verification-loop)
8. [Working with the user](#8-working-with-the-user)
9. [Case review: a car body](#9-case-review-a-car-body)

---

## 1. Decide what is true before modelling

- A reference assembled from fragments (game or scan meshes, several part files) is wrong in places: parts sit
  1-2.5 mm off (wheels, rims), sharp shapes come softened (a curved window edge where the car has a straight edge and
  a bend), recesses are smoothed over. Compare every detail with photos first. Photos decide shapes; the mesh decides
  sizes where both agree. Write the disagreements down before building.
- Openings and gaps come from the **outer crease lines** of the skin (`probe_reference mode="feature_lines"`, convex
  turns of 170-190°), not from mesh boundary loops: those are inner flanges, up to 10 mm off.
- Where the base deliberately differs from the reference (a bumper corner 2 mm further back), place the detail
  relative to the model's own surface: keep its recess depth and reveal, adapt its orientation. Absolute reference
  coordinates put it half outside the body.
- Check which reference part is visible from outside (body, black plastics, lamp) before deciding colour boundaries:
  hidden inner parts also fill a z-buffer.

## 2. Base surfaces: a curve network, not a fit

- Fitting the reference with dense sections (dozens of stations, ~90 points each) produced inflated, wavy, unreadable
  models three times. Build a curve network instead: 3D sketches with 4-8 points per spline, ~20-35 curves per half,
  agreed with the user before any surface.
- Surfaces patch by patch (boundary surface or loft), knit, form the solid, mirror. Skins with dir1 flow lines only are
  clean; dir2 curves make ripples between the flow lines. Since 6.39 this is a shape program: `model.curve`,
  `model.boundary_surface` / `model.loft_surface`, `model.mirror` of the half sheet, `model.knit(..., solid=False)`,
  `model.planar_surface(shell, at=...)` caps and `model.knit` into the solid, with a draft of every skin and the
  warnings `BOUNDARY_DIR2_RIPPLE_RISK` and `KNIT_T_JUNCTION` before the build (shape-programs.md, Surfaces).
  Tangency settings at the curves changed nothing in SolidWorks 2026 and are not offered.
- Fit the base to body panels only. Mask add-ons out of the reference first (mirrors, spoilers, lamps, handles, rails);
  fits that saw them leave lumps.
- Fix the base before detailing. Details cut into a wrong base have to be redone.

## 3. Details: local features at the end of the tree

- One detail = a handful of features appended at the end: plane, sketch, cut or boss, separate body, colour. The
  script reads its coordinates from data files, so a base change is a re-run, not a redo.
- One detail = one folder named after it (`group_features` at the end of its scripts; SKILL.md, "Keep the feature
  tree readable"). A later fix of the detail gets a folder of its own at the end (`Fog lamp L fix`): moving it up
  into the old folder rebuilds everything after it and can move other bodies.
- To change an existing detail, add features at the end (cut the extension, add the new piece, combine) rather than
  editing an upstream sketch. Upstream edits of chains with face references broke 12 features at once (section 6).
- Right side: build cuts on the main body explicitly from mirrored planes and sketches; mirror only separate bodies.
- Every mid-tree change rebuilds everything after it (minutes on ~800 features) and turns into `wait_operation`
  chains. Group such changes and prefer the end of the tree.

## 4. Reading the reference in a local frame

- **Frame from the detail itself.** Fit a plane to the detail's own face (a fog-lamp bezel was flat within 0.04 mm and
  faced 39° away from the body normal at that spot). Origin, u (horizontal), v (up), w (plane normal).
- **Height maps.** Z-buffer each reference part along w on a 0.05-0.1 mm grid; the same grid of rays on the model
  gives a difference map: where to cut, where to add. In `execute_python` (6.37) `height_map(origin, u, v, box,
  step, w)` casts it through `IModelDocExtension.RayIntersections`, 1000 rays per native call (10,000 rays in about
  4 s); `ray_cast` gives single hits with normals.
- **Outermost-part map.** For each grid cell, which part is on top (body / black plastic / lamp): this is the colour
  boundary and the true extent of the detail.
- **Creases.** `feature_lines` in the frame give recess edges and valleys (convex vs concave, turn angle).
- **Outline by design primitives.** Fit straight edges and tangent arcs to the extracted contour (a bezel: 3 lines +
  3 arcs, rms 0.05 mm). Lines + arcs make a readable sketch; dense polylines do not.
- **Facets.** Fit planes to the reference relative to its own detail plane; a planar facet within ~0.1 mm rms is one
  planar cut.
- **Fold periodic parts.** Wheel faces: polar raster, fold the 5 periods, extract half-angles per radius, then fit
  smooth window edges.

## 5. Recipes that held up

All in `execute_python`; each step accepted only when a probe ray hits where expected and the volume change is in
range. Since 6.37 `extrude_checked(..., toward=..., draft=..., scope=..., expect={probes, volume_delta, bodies})` is
that loop: it tries the direction, draft and offset sides (the one along `toward` first) and deletes every rejected
variant; a 25° niche from a plane above the part took one attempt.

Since 6.38 the planar recipes below also exist in the shape program, with a draft, edits and the same checks:
`model.plane` (also fitted to points), `model.outline` (lines, arcs, splines, holes), `model.extrude` with `cut` /
`join` on an explicit `scope`, `until=('up_to_body', c)`, `('up_to_face', model.face(...))`, `('offset_from_face',
model.face(...), d)` (negative d: a recess under the face) and `draft=(angle, 'outward'|'inward')`, and
`model.surface_curve` for a groove line projected onto the real surface. Prefer them for a new part: a rejected flag
variant is retried there too, and an edit of the host rebuilds what is fixed to it. Since 6.39 surfaces from curve
networks, knit, thicken, offset and a cut with a surface are shape-program constructors too (topic `surfaces`).

| Need | Recipe |
|---|---|
| Recess with sloped walls (lamp niche) | Sketch on the floor plane, cut outward, outward draft 25°, scope the main body; try reverse/draft side and keep the variant whose floor probe hits the floor and whose wall probe moved |
| Inset part (bezel, plate) | Boss from the same floor sketch, merge off → new body; raised rim/ring = boss merged with **feature scope = that body only** (mark 8, `UseAutoSelect=False`) |
| Lens / bore | Cut from the face plane, scope the part and the main body; the bore floor face takes the lens colour |
| Glass in a pocket | Pocket: cut "offset from surface" (T1=5, `TranslateSurface=True`) of the panel face; glass: boss "up to surface" = pocket floor, then cut "offset from surface" from the floor to the glass thickness |
| Thin raised strip on a curved panel | Boss "up to body" (T1=7, main body mark 1) from an outside plane, then cut "offset from surface" of the panel by the strip height, scope the new body |
| Planar facet / wedge | Cut from the fitted plane with walls along the plane normal (no draft): inward draft overhangs the facet, outward draft flares into the panel above |
| Lip, skid, valance | Plan outline extruded "up to body" (ray-test the outline first: any corner outside the body or over a cavity fails without a reason), then a side-profile cut through all, front-view slot and edge trims |
| Panel gap | Circular swept tube D 0.3 (merge off) along the gap, combine subtract; short pieces, each subtracted at once |
| Colour region | Projected split line (sketch mark 4, faces mark 1), colour faces by a geometric rule; since 6.40 in the program: `model.split_region` + `model.appearance(region, rgb)`, the zone found again after every build |
| Extend an existing window/inlay | Extension region = new outline − old outline, overlapping the old pocket by ~0.06 mm: pocket cut with the original recipe, new piece with the original recipe, combine add |
| Insert and pocket for printing in parts (car body print) | Since 6.46.0rc17 one call does it and checks the result: `insert_and_pocket(host, outline, plane, floor, clearance=0.10)` (`model_api_lookup("python_build")`). By hand: insert = a Move/Copy copy of the host intersected with a tool prism from the outline up to the floor skin; pocket = cut of the host with the outline offset by the clearance (0.10 mm, mitre corners) up to the same floor, scope = the host only. Inset an outline that comes from a split line or edge of the host by 0.03 mm (on the edge every Boolean fails, error 1058, and cuts make no feature); do not cut the copy up to the same floor surface the tool ends on. Check every insert against its host with `inspect_model(body_pairs)` |
| Clearance for parts already in exact-contact pockets | Scale the part about its centroid (factor 1 − 0.2 / extent along the in-plane axes: 0.10 mm a side) and lift it 0.02–0.10 mm along the face normal so it does not dip into the pocket floor, instead of recutting the pocket |
| Pocket for a part partly buried in the body | Host minus 8 copies of the part shifted to the corners (±0.10 mm along X, Y, Z): no sketches, at least 0.03 mm measured clearance |
| Name of a body after Combine | The result is called after the Combine feature and the names of the inputs stay reserved for good: give the result a new name at once (`rename_body` refuses an old one) |

## 6. Fragile constructs: do not

- **Delete features with raw `DeleteSelection2`.** Flag 1 is `swDelete_Children`, not "absorbed", and even 0 takes
  every feature that uses a deleted body: the session lost all right-side glass, the windshield and the rear glass
  that way (replayed on a copy in 6.36). Use `expert_tools` → `delete_features(names)`. It deletes exactly the named
  features, lists their dependents first, refuses while they would break, takes a checkpoint and keeps the rollback
  bar before the first of them (86 s for ten features of the 1490-feature body, 224 s without).
- **Edit an upstream sketch of a chain with face references** (offset copy → split line → delete face → converted
  edges → up to face). The pieces get new IDs, delete-face and converted edges dangle, the chain and its mirrors fail.
- **Read `GetEndConditionReference` without `AccessSelections`.** It answers `(None, 7)` for a healthy "up to body"
  too; the "empty reference" of the session was that. After a deletion, `feature_health()` (0.1 s on 860 features)
  lists every broken feature at once. `end_refs=true` reads the references themselves, at 10 s per extrude on the
  body.
- **Mirror cut features on a multi-body part.** The mirror takes every body in scope and renames them.
- **Assume names stick.** Combine, move and mirror rename bodies after themselves, and a body still called after its
  feature takes the name of the next cut. SolidWorks refuses a name a body carries elsewhere in the history (a
  consumed body, or this body at an earlier feature), so a plain rename back is ignored. `rename_body` (6.37) reads
  the name back and goes through a temporary name of its own when that works; give the bodies you refer to names of
  their own (they survive cuts).
- **Call combine "add" with a main body.** Pass `MainBody=None` and select every body with mark 2; with a main body
  only the tools were joined. `combine("add", bodies)` (6.37) does that and refuses `NO_OVERLAP` before anything
  changes.
- **Merge a boss with automatic scope next to touching bodies.** A rim on a plate that touched the main body merged
  all three. Scope the boss to the target body.
- **Accept a profile cut on one probe.** A dropped point in the profile list (off-by-one slice) left a diagonal
  closing line and a wedge under the whole centre; only a ray grid showed it.
- **Prepare for printing before the detailing is approved.**

## 7. Verification loop

- Per feature: probe rays at known points, volume change in range, body count and names unchanged.
- Per detail: a ray grid over the zone against the intended profile; feature error scan; renders from fixed cameras
  next to the reference rendered with the same camera; a photo crop of the same region.
- Before a risky step (mid-tree edit, deletion, rollback insert): `create_checkpoint` (or
  `execute_python(..., checkpoint=true)`). After it: `feature_health`, body list, render.
- Repaint new uncoloured faces by geometric rules at the end of every script; blanket repaints wipe deliberate zones.

## 8. Working with the user

- Agree the curve skeleton before surfaces; show every detail with a reference comparison; ask before print
  preparation.
- Keep scripts and data in a backed-up build folder with the order of runs; the part must be rebuildable from them.
  Run them with `execute_python(script_path=..., args=...)` and shared code with `register_helpers` (6.37): a
  failure then names the file and the line.
- Report what is approximate and what is not done.

## 9. Case review: a car body

220 mm model (1:20.9), ~860 features, 55 bodies, ~400 scripts, about a week.

| Area | What happened | Better way |
|---|---|---|
| Base body | v3-v8 fitted dense sections; rejected three times | Curve network from day one; separate panel meshes (`SW/04`) as the data source |
| Door gaps | First built from mesh boundary loops (inner flanges, up to 10 mm off) | Outer crease lines from `feature_lines` |
| Fog lamps | Narrow pocket along the body normal | Bezel frame from a plane fit, outline from lines + arcs, drafted niche, plate + rim + ring body, fitted wedge facet; niche tilted 8.5° to match the model's bumper |
| Front lip | Valance ended 3 mm too high; its "up to body" reference had become empty after earlier deletions | Rebuilt at the end: plan outline ray-tested, side-profile cut, shelf slot, corner trims, split-line skid colour; ray-grid check |
| Quarter window | Upstream outline edit broke 12 features; deleting them cascaded into mirrors and combines; restored from a copy | Local extension at the end: pocket extension, glass piece, trim band, combine add; right side explicit |
| Wheels | Rim face copied from an older reference part | Check which reference matches the photos (model_22: nuts on the spoke-pair axes, narrow windows from r 4.7) |
| Colours | Split and cut faces lost colours; a blanket repaint wiped the grille bar | Rule-based repaint at the end of each script |
| Print prep | Started before the detailing was approved | Last stage, on the user's go-ahead |
