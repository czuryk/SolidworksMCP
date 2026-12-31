# SolidWorks 2025/2026 COM Patterns & Gotchas

Why these matter: each cost a real debugging session. The server already
encapsulates them, but you need to recognize the symptoms — and you must
re-apply them by hand inside `execute_python`.

## Contents

1. [Units](#1-units-the-api-is-in-meters)
2. [Properties and methods](#2-property-vs-method--never-callable-on-a-com-object)
3. [Typed wrappers](#3-typed-makepy-wrappers-are-mandatory-for-feature-creation)
4. [VARIANT arguments](#4-variant-for-null-and-out-parameters)
5. [Freeze Bar](#5-the-freeze-bar-silently-kills-api-features)
6. [Dead-feature detection](#6-dead-feature-detection--getfaces-not-gettypename2)
7. [Boss and Cut flags](#7-verified-boss-vs-cut-flag-combinations)
8. [Selection marks and rays](#8-selection-marks-used-by-feature-creating-apis)
9. [Model and sketch coordinates](#10-modelsketch-coordinates-sketch_contour)
10. [Verified working view](#10a-verified-working-view)
11. [Return-value and naming quirks](#11-apis-that-return-a-bool-instead-of-the-feature)
12. [Modal dialogs](#13-modal-dialogs-swallow-api-calls)
13. [Long operations](#14-long-operations--the-mcp-timeout)
14. [Native tessellation](#15-native-tessellation-for-body-silhouettes)
15. [Traps in `execute_python` and their helpers](#16-traps-in-execute_python-and-their-helpers)
16. [Feature-tree traps in long COM pipelines](#17-feature-tree-traps-in-long-com-pipelines)

---

## 1. Units: the API is in METERS

SolidWorks COM takes/returns **meters** for every length. Native tools convert
from your `unit` (default mm) automatically. Inside `execute_python` you convert
yourself:

```python
x_m = 30.53 * 0.001                       # or:
x_m = automation._units.to_meters(30.53, "mm")
mm  = automation._units.from_meters(x_m, "mm")
```

Angles are in **radians** in the API (`math.radians(deg)`).

---

## 2. Property vs. method — never `callable()` on a COM object

In SW 2025/2026 dynamic dispatch, members like `FirstFeature`, `GetNextFeature`,
`GetTypeName2`, `GetFirstDocument`, `GetNext`, `IsSuppressed`, `RevisionNumber`
are exposed as **properties**, not methods. The classic antipattern
`if callable(x): x = x()` is fatal: **every live win32com dynamic object
implements `__call__`, so `callable()` is always `True`** — it then "calls" the
property and returns garbage/empty, silently truncating tree traversal (the bug
that made `list_features` return 1 feature instead of 20, and
`list_open_documents` crash with `Member not found`).

Rule: use the `com_get(obj, name, *args)` helper — property access first, method
fallback via `_FlagAsMethod`. Available in `execute_python`:

```python
feat = com_get(doc, "FirstFeature", default=None)
while feat is not None:
    name = com_get(feat, "Name", default="?")
    typ  = com_get(feat, "GetTypeName2", default=None)
    feat = com_get(feat, "GetNextFeature", default=None)
```

Symptoms of getting this wrong: `'int' object is not callable`,
`Member not found (-2147352573)`, traversals that stop after one element.

---

## 3. Typed makepy wrappers are mandatory for feature creation

`FeatureExtrusion3` / `FeatureCut4` (and `IMathUtility.CreateTransform`,
`GetModeler`) via **dynamic dispatch raise COM `61704` "Internal application
error"** (or `-2147417851` "server threw an exception"). They only work through a
**typed makepy** interface:

```python
fm = typed(doc.FeatureManager, "IFeatureManager")   # helper in execute_python
feat = fm.FeatureExtrusion3(...)                     # now works
```

**Members that simply DO NOT EXIST in dynamic dispatch** (`Member not found
-2147352573`), typed wrapper is the only path — live-verified list:
- `ISldWorks.GetModeler`
- `IModelDocExtension.CreateMeasure` (then `measure.Calculate(None)` works on
  the typed object; `Distance` is in meters, `IsIntersect` bool)
- `IModelViewManager.CreateSectionViewData` / `CreateSectionView` /
  `RemoveSectionView`

Notes:
- `EnsureDispatch` fails on SW objects ("cannot automate the makepy process") —
  the server generates the module from `sldworks.tlb` and wraps raw
  `obj._oleobj_`. Done once per process (`get_typed_module`).
- After makepy is cached, `Dispatch()` starts returning **typed** objects where
  `GetTitle`/`FirstFeature`/… become **methods**, breaking all property code. So
  the app is deliberately **force-wrapped back to dynamic**; typed wrappers are
  taken pointwise via `typed()`. Keep this in mind if you `Dispatch` yourself.
- The `advanced_*` / `revolve_boss` / `shell` / pattern / mirror tools already do
  this — you only need it in raw `execute_python`.

---

## 4. `VARIANT` for null and out-parameters

- **Null COM-object argument** (e.g. `SelectByID2`'s `Callout`): pass
  `VARIANT(VT_DISPATCH, None)` — plain `None` gives `Type mismatch, param 8`.
  Hidden inside the `select_by_id2` helper.
- **Out-parameters** (`Save3`, `Extension.SaveAs` errors/warnings): use
  `VARIANT(VT_BYREF | VT_I4, 0)` placeholders and read `.value` after.
- **SAFEARRAY of doubles** (`CreateTransform`): `VARIANT(VT_ARRAY | VT_R8, [...])`.
- **Array PROPERTY writes marshal corrupted without VARIANT.** Writing
  `Body2.MaterialPropertyValues2 = (0.62, 0.62, 0.64, …)` as a raw Python
  tuple/list "succeeds" but the stored array is garbage: RGB reads back as
  zeros (black body) or `1.95e-310`. Confirmed live on SW2026; write
  `VARIANT(VT_ARRAY | VT_R8, vals)` and **verify by reading the array back**.
  `set_body_transparency` / `set_body_color` do this (and change only the
  slots they own: transparency = index [7], RGB = [0..2]).

---

## 5. The Freeze Bar silently kills API features

If the Freeze Bar sits at the end of the tree, **every new API feature is created
frozen: 0 faces, no geometry, no error** (it reports type "ICE"). The server
calls `ensure_features_not_frozen()` on connect and before every feature op:
`SetUserPreferenceToggle(swUserEnableFreezeBar=461, False)` +
`EditFreeze(swMoveFreezeBarToTop=4, "", True)`. Manual tool: `fix_freeze_bar`.

Pitfalls learned the hard way:
- The move codes are `swMoveFreezeBarTo*`: ToEnd=1, Before=2, After=3, **ToTop=4**
  (an earlier wrong `EditFreeze(0,...)` did nothing).
- Dragging the bar in the UI can push the model into a rollback-like state where
  bodies stop displaying.
- A modal **Options** dialog open on screen swallows the API toggle.
- If the model is already corrupted, recover with
  `close_document(save=false)` + `open_document(...)` (disk copy is intact).

---

## 6. Dead-feature detection — `GetFaces`, not `GetTypeName2`

A feature with **`GetFaces == 0` is dead** (SolidWorks creates empty features for
infeasible parameters). `GetTypeName2` is **unreliable** for health — it returns
"ICE" even for healthy extrusions via dynamic access. All feature tools verify
via `feature_face_count()` and delete dead features (`auto_verify`).

**Patterns and mirror report `GetFaces` unreliably too** (0 even on success), so
`_verify_and_finish` treats them as alive if `GetFaces > 0` **OR** the model's
total face count changed (delta signal).

Some features legitimately have 0 faces and are never "dead": `ProfileFeature`
(sketches), `RefPlane`, `RefAxis`, origin, and folders (`FtrFolder` with its end tag,
`EqnFolder`, `MaterialFolder`, every `*Folder` type): `get_feature_status` answers `FOLDER`.

---

## 7. Verified Boss vs. Cut flag combinations

Boss and Cut interpret `direction_flip` (Dir), `offset_reverse` (OffsetReverse1)
and `flip_start_offset` differently. When in doubt, set **`auto_flags=true`** and
read the returned `chosen_flags`. In `execute_python` the same search is
`extrude_checked(kind, sketch, end, toward=..., scope=..., expect=...)`: it tries the
variants, checks rays and the volume change, deletes the rejected ones and lists every
attempt (`model_api_lookup("python")`).

Until 6.35 the end-condition codes were shifted from "through next" on:
`up_to_surface` went out as offset from surface, `offset_from_surface` as up to
body, `through_next` as up to vertex, and the legacy `cut_extrude` cut "through all,
both directions" on one side only. Blind, through all and mid plane (all that shape
programs use) were right. Rows marked 6.35 were measured with the swconst codes on
SW2026 SP2.1 (`tests/live_end_conditions.py`: circles cut from the Top plane into a
20 mm cube up to its top face); rows marked "before 6.35" with the shifted codes:
confirm those with `auto_flags=true` and `feature_bbox`.

| Intent | Tool | `direction_flip` | `offset_reverse` | `flip_start_offset` | Measured |
|--------|------|:---:|:---:|:---:|---|
| Cut, up-to-surface | `advanced_cut` | false | — | — | 6.35 |
| Cut, offset-from-surface, ending `depth` short of the face | `advanced_cut` | **true** | false | — | 6.35; `true`/`true` ends `depth` beyond the face, `false` fails |
| Boss, offset-from-surface (into wall) | `advanced_extrude` | false | false | — | before 6.35 |
| Boss, up-to-surface | `advanced_extrude` | false | — | — | before 6.35 |
| Cut, start outside then cut inward to a surface offset | `advanced_cut` | false | — | **false** (with `offset_reverse=true`) | before 6.35 |
| `through_all` on a sketch lying on the bottom face | either | **true** | — | — | code unchanged in 6.35 |

Rule of thumb: if a feature is dead or lands on the wrong side, first flip
`direction_flip`; for offset/up-to-surface conditions also try `offset_reverse`;
for `start_condition="offset"` also try `flip_start_offset`. `auto_flags`
enumerates exactly the relevant subset.

**Measured 6.37 with raw FeatureExtrusion3 / FeatureCut4** (sketch on the Top plane,
normal +Y): a boss with `Dir=False` runs along the sketch normal, a cut with `Dir=False`
against it (toward the normal SolidWorks makes no feature); `Dir=True` reverses both.
`Ddir1=True` ("draft outward") makes the profile grow away from the sketch for boss and cut
(20 mm square, 10 mm, 10°: 4746.8 mm³ outward, 3336.1 inward). A cut "offset from surface"
from a sketch above the face, ending 3 mm past it, needed `offset_reverse=true`. A round
profile followed the same direction rule as a rectangle. In a script, `extrude_checked`
uses these facts to order its attempts and checks each one with rays and the volume.

**Flag facts confirmed in later sessions:**
- `flip_start_offset` controls the **direction of `start_offset`** for
  `start_condition="offset"`; with the default the start can move to +Z when
  you meant −Z, planting the feature in the wrong material. `auto_flags` finds
  a *live* variant, which may still be the wrong side geometrically.
- The cut direction at `direction_flip=false` **differs between a
  lines-only contour and a contour containing arcs** (the contour normal ends
  up different).
- Because of both: check `data.feature_bbox`; for an intersecting scoped cut,
  prefer `data.newly_affected_region_bbox` and retain
  `data.connected_result_face_bbox` as topology context. Pass `expected_bbox`
  to guard the affected region when available (auto-rollback if outside).
  `auto_flags=true` +
  `expected_bbox` searches for the combo that is live AND in the right zone —
  this closes the class of "false merge / wrong side" failures that once cost
  ~10 blind iterations.

---

## 8. Selection marks (used by feature-creating APIs)

The mark tags a selection so the feature API knows its role.

| Mark | Meaning | Where |
|:---:|---------|-------|
| 0 | Profile sketch | extrude/cut/revolve profile |
| 1 | End-condition reference face (dir-1) | `ref_face_ray` up_to/offset_from_surface |
| 2 | Mirror plane; pattern direction-2 | mirror / linear_pattern dir2 |
| 4 | Pattern seed feature(s); dir-2 end ref | linear/circular_pattern seeds |
| 8 | **Cut feature-scope body** | `advanced_cut` `scope_bodies` |
| 32 | Start-condition reference face | `start_face_ray` start_condition="surface" |

**Cut feature scope requires Mark=8 + `UseFeatScope=True` + `UseAutoSelect=False`**
— with Mark=2 the feature is not created at all. Pattern marks: direction entity
=1 (dir2=2), seed features=4. Mirror: plane=2, features=1, faces=128,
bodies=256. Body mirror requires `IBody2.Select2(append, SelectData)` with
`SelectData.Mark=256`; feature `Select2` takes an integer mark instead.

---

## 9. Ray selection beats coordinate selection

`SelectByID2` by coordinates is brittle (tolerance ~0.01 mm at rounded values).
`SelectByRay` is robust and is how the server picks reference faces/edges. A ray
is `{"origin":[x,y,z],"direction":[dx,dy,dz]}` (user units; direction
auto-normalized). **It hits only visible bodies** — `show_body` the target,
`hide_body` occluders. Ray probing uses `SelectByRay` + `GetSelectionPoint2`
because `IModeler.GetRayIntersections` is absent from the SW2026 typelib.

---

## 10. Model↔sketch coordinates (`sketch_contour`)

`sketch_contour` transforms your model-coordinate points into the sketch plane
via `ModelToSketchTransform.ArrayData` (16 doubles, row-major rotation r11..r33,
translation at [9..11], scale at [12]; row-vector convention). From the same
transform: sketch **+Z axis = ArrayData[2,5,8]**, sketch **+Y = ArrayData[1,4,7]**
— used to auto "Normal-To" the view.

The old "invisible sketch lines" bug was `SketchManager.DisplayWhenAdded=False`
paired with `AddToDB=True`: geometry entered the DB but wasn't drawn until a
rebuild. Fixed by removing that and issuing `GraphicsRedraw2()` (not
`EditRebuild3`, which would close the sketch).

---

## 10a. Verified working view

Never implement active-sketch Normal To as an unconditional `Ctrl+8` or command
169 call. SOLIDWORKS can toggle an already aligned view to the opposite side.
Read `IModelView::Orientation3`, derive the sketch basis from
`ISketch::ModelToSketchTransform`, choose the nearest side/up, and verify all
three axes after every native or matrix attempt. `solidworks-mcp` encapsulates
this in `normal_to_sketch` and the sketch mutation guards.

Fit is also a postcondition, not a fire-and-forget command. Measure the active
geometry through `IModelView::Transform` and the view frame. On SW2026,
`ViewZoomTo2` can over-zoom a flat 3D box, and changing `Scale2` silently changes
the zoom pivot in `Translation3`; preserve and restore that translation before
the final measurement. Read [`working-view.md`](working-view.md) for the exact
contract, diagnostics, examples, thresholds, and limitations.

---

## 11. APIs that return a bool instead of the feature

`InsertFeatureShell` and `InsertAxis2` return a **bool**, not the created
feature. Fetch the newest feature with `FeatureByPositionReverse(0)` and confirm
its `GetTypeName2` (`"Shell"` / `"RefAxis"`). The server handles this internally.

---

## 11a. Renames silently fail on name collision

Setting `feat.Name = "X"` when a feature named `X` already exists **does
nothing and raises nothing** — SW keeps the default name (`Cut-Extrude1`) while
the old server code reported success with the requested name (a nameless
feature was later found in the tree only by eye). All rename paths now read
back the **actual** `feat.Name`, auto-suffix on collision (`X_2`) and return
`rename_warning`. In `execute_python`, never trust an assignment to `.Name` —
read it back.

---

## 11b. Bodies merge and overlap silently

Two facts that cost a whole session each:
- **`merge=true` swallows zero-gap neighbours.** A boss added to body A whose
  faces coincide with body B merges B in as well — the only trace is
  `bodies 3 → 2`. The tools now return `merged_bodies` (names) and accept
  `expected_merge_bodies` (auto-rollback if anything else merged).
- **Separate bodies (merge=false) may overlap with NO warning anywhere.** For
  print-in-place designs the collision is invisible to every listing/screenshot
  tool. `check_clearance(a, b, min_clearance=…)` is the check: IMeasure min
  distance + intersection volume via body copies + `Operations2`.

---

## 11c. `Operations2` needs the LARGE swBodyOperationType constants

`IBody2::Operations2` takes `swBodyOperationType_e`: **SWBODYINTERSECT=15901,
SWBODYCUT=15902, SWBODYADD=15903** — mapping VERIFIED LIVE on SW2026
(15901 on disjoint bodies → empty result; 15903 → union lumps whose volume
equals the SUM of both bodies — that false "interference" is how the swap was
caught). Do not trust doc snippets that swap ADD/INTERSECT. Passing a small
int (e.g. `2`) fails with `err=2`. Also: call it on a **temp copy**
(`body.Copy2(False)`), never on the live body; typed `IBody2` handles the
ByRef error out-param (returns a `(bodies, err)` tuple). `check_clearance`
additionally sanity-checks result volume ≤ min(source volumes) — an
"intersection" bigger than a source body means the op didn't intersect. For a
Combine feature use the helper `combine(op, bodies, check=True)` in `execute_python`:
it runs this check on copies first and answers `{ok: false, reason}` instead of
leaving a failed feature. A body with kernel faults (`IBody2.Check3`) makes the check on
copies meaningless: `combine_check` answers `PRECHECK_UNAVAILABLE` and `combine` runs the
native Combine and checks the result (`precheck: skipped`, `guard`); see troubleshooting.

---

## 12. Meaningless return values (live-verified on SW2026)

- `ShowNamedView2` returns `None` on success (not a bool). Treat **only an
  explicit `False` as failure** (this once broke `set_view_orientation`).
- `IModelViewManager.RemoveSectionView()` returns **`False` on actual
  success** — the section view is verifiably off afterwards. Ignore the
  return; only an exception matters.
- `IModelDoc2.SaveAs3(path_to_image)` can return **`False` while writing the
  file anyway** (seen with Section View active). The reliable success signal
  is "file exists afterwards" (delete any stale file first) — the screenshot
  tools do exactly that.
- Section view data members are named `FirstOffset` / `FirstReverseDirection`
  (NOT FirstPlaneOffset/FlipFirstPlane); showing the section is
  `CreateSectionView(data)` (its bool IS meaningful), hiding is
  `RemoveSectionView()`.

---

## 13. Modal dialogs swallow API calls

An open modal dialog (Options, a Save prompt, an error box) blocks the SolidWorks
main frame and can silently stall COM. Detection identifies the main frame
strictly by its owning `SLDWORKS.exe` process, not by title.

What's Wrong (the rebuild error list) is the exception since 6.36. It is a modeless
`#32770` window and the API keeps working while it is open. The server turns
"Show errors every rebuild" off during its calls. When What's Wrong is the only
window in the way, the preflight or postflight closes it with its Close button and
lists it under `closed_dialogs`, with the feature errors.
`recover_environment` does the same on request, without a policy since 6.37
(`dialog_policy={"rebuild_error": "close"}` also while `SOLIDWORKS_MCP_REBUILD_DIALOGS=1`
keeps it). In a script, a rollback and roll forward (`AccessSelections` /
`ReleaseSelectionAccess`) on a broken tree opened it at once.

A window parked outside every monitor does not block either (6.37.0rc3): SolidWorks keeps an
untitled `#32770` notification template ("Title", "Description", "Button1") at about
(-19600, -20300) for a few seconds; `window_details` marks it `offscreen`.

Preflight never closes any other existing dialog. It returns a structured UI-blocked
state and requires a human to inspect and clear it. During an explicitly guarded
operation, a process-isolated watchdog may resolve only a strongly classified
`dimension_modify` dialog with matching operation, transaction, request, and
expected text context. It captures a full-window screenshot before sending the
targeted known action. A generic `#32770` window, an unknown dialog, or a weak
causal match is never sufficient for auto-resolution.

See [`transactions-and-safety.md`](transactions-and-safety.md) for the exact
guard contract and post-recovery invariants.

---

## 14. Long operations & the MCP timeout

A tool call waits up to 600 s (1200 s when asked) with Kiro or Claude Code as the MCP client
and 115 s (170 s when asked) in the Claude desktop app, 45 s in its versions before 19.39161. A longer operation keeps running on the single
STA owner and the call answers `status: RUNNING` with an `operation_id`;
`wait_operation(operation_id)` returns the original result. This applies to
`execute_python` as well, so `execute_python_async`, `get_job_result` and
`list_jobs` are deprecated (they remain callable through `expert_tools`).

High-level deep analysis and the UI watchdog use isolated worker processes when
available. Keep CAD mutation in the owning COM apartment; pass serialized plans
or analysis results across the boundary, never COM pointers.

---

## 15. Native tessellation for body silhouettes

Projected body comparison uses SolidWorks' own body meshes: since 6.34 one silent
SaveAs of the part to 3MF (the STL of a body's faces as the fallback), the same
meshes as `export_model`. Preserve model-space coordinates, project with the
declared standard orientation, and set mesh deviation below the acceptance
tolerance. Do not derive the production silhouette from a viewport screenshot. In a
script, do not read `ITessellation` facet by facet (several COM calls per facet:
minutes on a large body) and do not change the STL export options without
restoring them; prefer `compare_reference(source="native")`,
`inspect_model(precision="tessellation")` or `export_model`. See
[`verification-and-export.md`](verification-and-export.md#compare-a-body-silhouette).

---

## 16. Traps in `execute_python` and their helpers

Seen in real sessions, each one a failed `expert_tools` call:

| Symptom | Cause | Form that works |
|---|---|---|
| `'str' object is not callable` on `doc.GetTitle()` | a property in dynamic dispatch | `doc.GetTitle`, `com_get(doc, 'GetTitle')` or `doc_title(doc)` |
| `Member not found` on `face.GetClosestPointOn(...)` | not exposed by dynamic dispatch | `typed(face, 'IFace2').GetClosestPointOn(x, y, z)` (metres) or `closest_point(face, xyz_mm)` |
| `Member not found` on `surface.Identity()` | same | `typed(surface, 'ISurface').Identity()` or `surface_kind(face)` |
| `'tuple' object is not callable` after `GetExtremePoint` | it returns `(ok, x, y, z)` once | `typed(body, 'IBody2').GetExtremePoint(0, 1, 0)` and index it, or `extreme_point(body, (0, 1, 0))` (mm) |
| SolidWorks stays slow or reports a command in progress after a script | `ISldWorks.CommandInProgress` is a counter on SW2026: every `True` adds one, every `False` removes one, it reads `True` while the count is above zero | Leave it to the server (its scopes write once each); a script that sets `True` sets `False` exactly once in `finally`. A count left by a killed client is released on connect |
| A selected body is saved as an STL with missing faces or no facets | SaveAs of a selected body on SW2026 | Select all faces of the body (one `AddSelectionListObjects`), or let `export_model` write the meshes |
| `TypeError: There is no interface object registered that supports this IID` from `obj._oleobj_.QueryInterface(iid)` | pywin32 has no wrapper for SolidWorks interfaces, so the IID alone fails for every object | `QueryInterface(iid, pythoncom.IID_IDispatch)`, or `cast(obj, "IFeature")` and `supports(obj, "IFeature")` |
| A wrapped object answers with another method's result (`typed(sketch, "IFeature").GetSpecificFeature2()` gave a tuple) | `typed()` keeps the dispatch the object came with; a sketch is also a feature, but its dispatch calls `ISketch` methods | `cast(obj, "IFeature")`: QueryInterface first, `None` when the object has no such interface |

The `execute_python` namespace has these helpers, all in millimetres:
`closest_point(face, xyz)`, `extreme_point(body, direction)`, `face_owner(face, ownership=None)`,
`body_by_name(name)`, `surface_kind(face)`, `doc_title(doc)` and `robust_bbox(body)` (exact extents:
`GetExtremePoint` checked against the body's tessellation). A failed call carries
`details.call_hint` with the form that works.

6.37 adds helpers for the traps of the car body session (live on SW2026 SP2.1,
`tests/live_script_helpers.py`):

| Need | Helper |
|---|---|
| Points of a sketch, a segment or a spline in model mm, also for a sketch that is not active | `sketch_points_mm(sketch or segment)`, `spline_points_mm(segment)`, `sketch_to_model(sketch, points)`, `model_to_sketch(sketch, points)`, `as_sketch(name or feature)` |
| The typed definition of a feature | `feature_data(feature or name, access=False)`. `access=True` calls `AccessSelections`: the model rolls back and the part reads as changed; end with `modify_definition(feature, data)` → `{ok, modified, error_code}` or `data.ReleaseSelectionAccess()` |
| Errors and references | `error_code(feature)` → `(code, warning)`, `end_condition_refs(feature)` |
| Select anything with a mark | `select(entities, mark=0, append=False)`: features or names, bodies, faces, edges, vertices, sketch segments and points, each with its own call |
| Another interface of an object | `cast(obj, "ISketch")` (`None` when it has none), `supports(obj, interface)` |
| Combine bodies | `combine(op, bodies, name=None, check=True, keep_name=False)` with `add`, `subtract` (the first body is the main body) or `intersect`: tried on temporary copies first, so `NO_OVERLAP` and `NOT_JOINABLE` come before anything changes; with a faulty body `precheck: skipped` and a `guard` on the result; `COMBINE_FAILED` when SolidWorks made no feature, with `kernel_errors` and `coincident` (faces in one plane); `combine_check(op, bodies)` alone changes nothing |
| Kernel faults of a body | `body_faults(body)` → `[{code, code_name, entity, point_mm, features}]` (`IBody2.Check3`); a script answer lists `changes.kernel_faults` for the bodies it changed |
| Build without a shape program (6.45) | `model_api_lookup("python_build")`: features and bodies (`feature`, `exists`, `last_feature`, `bodies`, `volume`, `bbox`, `snapshot`/`diff`), planes and curves (`plane`, `curve`, `outline`, `hide`), surfaces (`skin`, `loft_surface`, `planar_surface`, `offset_surface`, `knit`, `thicken`, `cut_with_surface`, `delete_face`), edges (`edges`, `fillet`, `chamfer`), bodies (`copy_body`, `move_body`, `delete_bodies`), tree (`suppress`, `set_sketch_plane`, `rollback_to`, `reorder_feature`, `group_features`; the same as expert commands with a checkpoint since 6.46.0rc18) |
| Trim, extend, fill a sheet; replace or move a face (6.45.0rc11) | `trim_surface(name, sheet, tool, keep=point)` (or `remove=point`; one tool, a sheet, a plane or a sketch, and one piece per call: trim again for the next), `extend_surface(name, edges, distance, linear=False)` (edges of one sheet), `fill_surface(name, edges, tangent_to=(), merge=False, solid=False)` (tangent next to the bodies named, contact elsewhere; `solid=True` closes an open shell), `replace_face(name, faces, with_sheet)` (`BODY_PAST_SHEET` when the body would reach past its old box and the sheet), `move_face(name, faces, distance= \| translate=[dx, dy, dz] \| rotate={'point', 'angles'})`; each answers `measured {before, after}` and deletes a result that fails its check again. 6.46.0rc26: `trim_surface(..., [tools], keep=)` trims in turn (a mutual trim makes no feature on SW2026), `extend_surface(..., up_to=plane \| sheet \| face)` or `up_to_point='Point1@Sketch'`, `move_face(..., rotate={'about': edge \| axis name, 'angle': deg})`, `fill_surface(..., curvature_to=...)` with `continuity` (G1, G2 jump) measured |
| A mutual trim of sheets; a variable radius between vertices (6.46.0rc51) | `trim_mutual(name, sheets, keep=[point of each sheet], sew=True)`: each sheet trimmed by copies of the others and the pieces knitted into `name` (SolidWorks' own mutual trim keeps a fixed piece through the API); checked by area, points and shared edges (`POINT_OFF_SHEET`, `POINT_ON_THE_CUT`, `WRONG_PIECE`, `NOT_SEWN`). `fillet(name, edges, [(point, r), ...], split_edges=True)`: a point between vertices becomes a vertex by a split line across a flat face next to the edge (it stays on the face), then the variable radius takes it (measured within 0.01 mm). `trim_surface` picks its piece face-on; `edges(near=)` measures curves along them |
| A sweep along pieces from several sketches or edges (6.46.0rc47) | `composite_curve(name, pieces)`: sketches (one chain each), sketch segments, or edges and `edges()` items that meet end to end (all on mark 1; a sketch apart from the others is dropped silently by SolidWorks: `PIECES_DROPPED` deletes the curve), then `sweep_checked(kind, path=name, diameter=)`; a curve feature path is sampled along its edges (`IEdge.Evaluate2`: before 6.46.0rc47 a line's curve ran past its ends and the sweep was refused as `OFF_PATH`) |
| Split lines, a skin over a body by rays, a face moved up to a surface (6.46.0rc46) | `split_line(name, sketch, faces=[...] \| body=...)`: the sketch projected onto the faces (with `body=` the faces rays from the sketch meet; a window beside a cylinder splits both sides) → `new_faces`; `skin_from_rays(name, body, frame={'origin', 'u', 'v', 'direction'}, box=[u0, u1, v0, v1], step, offset=0)`: a sheet through rows of ray hits (every ray must hit; `fit.between_max_mm` says how close it follows the body between the rays); `move_face(name, faces, up_to=plane \| face \| sheet, offset=0)`: the faces take the shape of the target (a tilted plane tilts them), `offset` mm short of it |
| Mirror bodies with their names; a name lost to a feature (6.46.0rc44) | `mirror_bodies(bodies, plane, merge=False, names=None)`: about Front/Top/Right, a plane, or a planar face or ray hit; each mirror gets `names[i]` or `'<source>_mirror'` (a name in use is refused first) and is checked against its source (volume, mirrored centroid); `merge=True` joins a mirror touching its source under the source's name (one that does not touch makes no feature: mirror without merge). A script answer's `changes.name_lost [{was, now}]` names a body now called after a feature (a suppression round trip turned Raw into Cut-Extrude1): `rename_body(now, was)` gives the name back |
| A sketch drawn in model mm; a plane offset from a plane or face (6.46.0rc43) | `with sketch('Top' \| plane \| face \| ray hit, name) as s:` then `s.line`, `s.polyline(points, closed=False)`, `s.arc3(start, middle, end)`, `s.circle(center, r)`, `s.ellipse(center, major_end, minor_end)`, `s.spline(points)`, `s.centerline(a, b)`, `s.offset(distance)` (a closed contour grows with distance > 0, shrinks below 0); a point off the plane raises and deletes the sketch; `s.result` names `regions`, `contours`, `open_ends`. `plane(name, base='Top' \| plane \| face, offset=mm)`: linked to its base, along the base's normal (Front +Z, Top +Y, Right +X, a face outward), read back and flipped when SolidWorks took the other side |
| Edges by face loop, convexity or tangent chain; variable-radius and full-round fillets (6.46.0rc42) | `edges(body, loop_of=face \| ray hit \| point)` (each with `outer`), `edges(body, convex=True \| False)` (each with `convexity`, `dihedral_deg`: 90 at a box edge, 270 at the foot of a post; tangent edges are neither), `edges(body, tangent_chain=edge \| item \| point)`; `fillet(name, edges, [(vertex point, r), ...])` makes a VarFillet with a radius at every vertex (read back from the definition, `measured_mm` on the fillet face; no radius between vertices through the API); `full_round(name, side1, middle, side2)` replaces the middle faces by a round tangent to both sides (`radius_mm` measured) |
| Rename a body | `rename_body(body, name)` → `{name, refused, reason, via, pinned}`: reads the name back; when SolidWorks refuses and no other body has the name, it goes through a temporary name of its own (`via`). The name the body already has is pinned the same way (`pinned`): writing it again alone leaves the body called after its feature, and the next cut renames it. When SolidWorks does not take the name back the body keeps the temporary one: `refused`, `part_changed: true`, `name` is what it is called now (6.46.0rc35) |
| Insert and pocket for printing (6.46.0rc17) | `insert_and_pocket(host, outline, plane, floor, clearance=0.10, inset=0.03, extra_bodies=(), names={'insert', 'pocket'}, direction=None, min_wall_mm=None, keep_failed=False)`: the outline one closed polygon on the plane (or `{'circle': [center, r]}`), the plane on or outside the host surface (the insert top is that surface), the floor a depth in mm under the plane, a sheet body or a plane; the insert outline inset by `inset`, the pocket outline offset from it by `clearance` (the insert rests on the floor); two boss tools to the floor, the host copy intersected with one, the host minus the other, names kept. A refused step and a failed check roll everything back (`step`, `reason`, `details`; `keep_failed=True` keeps a result that fails a check); `checks`: faults, `overlap_mm3`, `insertion`, `walls` (`gap_min_mm`, `host_wall_min_mm`), `thickness` (`insert_min_mm`, `host_floor_min_mm`). `insert_fit(insert, host, direction, clearance=None, min_wall_mm=None)` checks any pair. 6.46.0rc25: the outline may be one loop of segments (`{'line'}`, `{'arc': [a, mid, b]}`, `{'spline'}`, sampled 0.005 mm off the curves) and the floor `{'offset': d}` (d mm under the host surface: an insert under a curved face has one thickness) |
| A cut or boss checked by rays and volume | `extrude_checked(kind, sketch, end, depth, toward, draft, scope, merge, expect, name)` (an end at a plane: `{"type": "up_to_face", "plane": name}`): the variants of direction, draft side and offset side, the one along `toward` first; every rejected one deleted again (`NO_FEATURE`, `FEATURE_ERROR`, `NO_CHANGE`, `PROBE_MISMATCH`, `VOLUME_OUT_OF_RANGE`, `BODY_COUNT`), its sketch kept; scope bodies keep their names. Since 6.46.0rc18 `merge=<body>` joins that body only, and the guard (`guard=True`) rejects a variant that changes another body or adds bodies (`OTHER_BODIES_CHANGED`, `NEW_BODIES`: a merge with a body the boss does not touch, a cut that splits its body; `expect={'bodies': n}` allows it) |
| A sweep or a sweep cut checked against its path (6.46.0rc18) | `sweep_checked(kind, path, diameter= \| profile=, scope=, merge=, expect=, name=, piece_mm=15, fallback='report')`: the path a 2D or 3D sketch selected as a feature object (mark 4), a round profile without a sketch; checks path length x profile area (`VOLUME_OFF_PATH`), rays from five points of the path (`OFF_PATH`), the guard; a failed sweep is deleted again. `NO_FEATURE` comes with `diagnosis`: `tightest_bend` against `profile_radius_mm` (`BEND_TIGHTER_THAN_PROFILE`) and, for a round profile, the pieces of `piece_mm` that do not build (`failed_pieces`; `fallback='use'` keeps the pieces when all build) |
| A loft or a loft cut checked against its sections (6.46.0rc31) | `loft_checked(kind, profiles, guides=None, scope=, merge=, expect=, name=, closed=False, volume_tolerance=0.05)`: profiles two or more closed sketches in order (mark 1; a 3D sketch of one closed contour too, selected as that contour, no estimate), guides sketches or curve features (mark 2); between profiles on parallel planes a new body holds at least the frustum h/3 (A1 + A2 + sqrt(A1 A2)) of their areas less `volume_tolerance` (similar sections exactly, dissimilar ones more: a rectangle 40 x 10 to a square 10 x 10 1.0714; a square to itself turned 45 degrees 0.9024: `VOLUME_OFF_SECTIONS`, deleted again; cuts and merged bosses are not checked against it, 6.46.0rc35); kernel faults the loft added, guard, `expect`; `PROFILE_NOT_CLOSED`, `PROFILE_SEVERAL_CONTOURS` before anything changes |
| A sweep along a helix or a curve through points (6.46.0rc31) | `sweep_checked(kind, path=<curve feature>, diameter=)`: a curve feature with edges is selected as a feature object with mark 4 (`selection: curve_feature`) and checked like a path sketch (length x area, rays along the path) |
| A revolve or a revolved cut checked against Pappus (6.46.0rc21) | `revolve_checked(kind, sketch, axis=None, angle=360, scope=, merge=, expect=, name=)`: axis None is the centerline of the profile, else a reference axis or a sketch with one line (a reference axis is made through it); checks area x centroid distance x angle (`VOLUME_OFF_AXIS`; nested contours by the odd-even rule: two concentric circles revolve to the ring, 6.46.0rc36) and a point of the profile turned by half the angle (`OFF_AXIS`; a cut under 360 degrees only when every probe point stays in material, else `about_axis_skipped`), the guard; a failed revolve is deleted again, also with its axis on an exception. `NO_FEATURE` names `NO_AXIS`, `PROFILE_CROSSES_AXIS`, `CUT_MISSES_BODIES`. Raw: a revolved cut needs `Merge=True`, scope bodies mark 1 |
| Curvature and smoothness of faces (6.46.0rc24) | `curvature(face, point)` -> principal curvatures (1/mm, positive convex), radii, directions, kind; `surface_grid(face, n=12)` samples inside the trimmed face; `smoothness(body or faces, grid=12)` -> per face curvature range and `ripples` (sign changes of the mean curvature), per edge `g1_max_deg`, `g2_max_jump_per_mm` and kind (corner, kink, tangent, smooth); `inspect_model(smoothness={...})` answers the same |
| Many rays | `ray_cast(origins, directions, bodies=None, mode="first", faces=False)` → per hit `{point, distance, normal, body, kind}`, 1000 rays per native call (10,000 rays in 4.3 s); `height_map(origin, u, v, box, step, w=None, out_path=None)` is a grid of first hits (`.npz` with `out_path`); `face_id(face)` |

`script_path` runs a file under its own name and `args` reaches it as `ARGS`;
`namespace="session"`, `register_helpers(paths)` and `reset_namespace` replace
`exec(open("swlib.py").read())` at the top of every script.

`IBody2.GetExtremePoint` alone can miss an extreme next to a trim or groove edge by tenths of a
millimetre (Y 11.91 instead of 12.30 on a lofted canopy): use `robust_bbox` when a size matters.

---

## 17. Feature-tree traps in long COM pipelines

Seen on a ~860-feature multi-body part built through `execute_python` (each cost a rebuild or a restore from a copy).
Strategy for such projects: [freeform-projects.md](freeform-projects.md).

| Symptom | Cause | Do |
|---|---|---|
| Deleting a few broken features also removed mirrors and combines; bodies vanished | `DeleteSelection2(1)` is `swDelete_Children` (absorbed is 2), and even 0 takes the features that use a deleted body (mirror, combine, fillet, extrude up to it). Measured 6.36 on a copy of the car body: the session's call removed the six mirrors and combines again | `expert_tools` → `delete_features(names)`: exactly the named features (`swDelete_Advanced` = 4), dependents listed first, a checkpoint, the rollback bar handled. In a script: `DeleteSelection2(4)`, the last in the tree first |
| `GetEndConditionReference(True)` answers `(None, 7)` | Without `IExtrudeFeatureData2.AccessSelections(doc, None)` it answers `None` for a healthy feature too; the reference is only readable between `AccessSelections` and `ReleaseSelectionAccess` | `feature_health(scope={"names": [...]}, end_refs=true)`. Each read rolls back and rebuilds forward: 10 s per extrude on the 860-feature car body |
| A feature that worked fails after a deletion earlier in the tree | Its parent went with the deletion | `feature_health()` (0.1 s) lists every broken feature at once, before any rebuild; `delete_features` names the dependents before deleting |
| An absorbed sketch survives the deletion of its feature, or appears twice in a feature walk | Selected together with its feature it is released as a sketch of its own (SW2026); the API traversal returns it at the top level and as a sub-feature | Delete the feature first, the sketch afterwards (or `DeleteSelection2(4 + 2)`); de-duplicate names |
| Editing an upstream sketch breaks a whole chain and its mirrors | Delete-face, converted edges and up-to-face features hold face IDs that the re-split surface no longer has | Change such details with new features at the end of the tree (extension cut, new piece, combine) |
| `InsertCombineFeature(15903, main, tools)` creates nothing, or joins only the tools | Add takes no main body | `combine("add", bodies)` (6.37), which also refuses `NO_OVERLAP` on temporary copies first. Raw: `InsertCombineFeature(15903, None, [all bodies])` with every body selected with mark 2; subtract keeps main + tools (marks 1 / 2) |
| Body rename silently ignored | A body without a name of its own is called after the last feature that changed it, and SolidWorks refuses a name a body carries elsewhere in the history: a body a combine consumed, or this body at an earlier feature (made by BOX, cut by POCKET: called POCKET, refuses BOX). Feature names as such block nothing (measured 6.37.0rc3) | `rename_body(body, name)` reads it back and goes through a temporary name of its own (`via`) when the body's own history is the reason; a consumed body's name stays refused. Give bodies you refer to names of their own: they survive cuts and feature renames. `rename_body(body, its_current_name)` pins a name that only came from the feature (6.46.0rc30) |
| A cut or boss needed 2-4 tries (direction × draft side × offset side), and a live variant was still the wrong one | Each flag has two values and SolidWorks builds several of them | `extrude_checked(..., toward=..., expect={probes, volume_delta, bodies})`: the predicted variant first, each checked by rays and volume, rejected ones deleted |
| Merged boss (rim on a plate) swallowed the neighbouring main body | Automatic scope merges every body the boss and its target touch | `UseFeatScope=True`, `UseAutoSelect=False`, target body selected with mark 8 |
| `float()` / `TypeError` on spline or transform data | `ISketchSpline.GetPoints2()` returns `ISketchPoint` objects; a non-active sketch's `ModelToSketchTransform.ArrayData` comes back as `CDispatch` | `spline_points_mm(segment)`, `sketch_to_model(sketch, points)` (6.37, typed `IMathTransform`, also for a sketch that is not active) |
| `GetErrorCode2()` result compared to 0 never matches | It returns `(code, is_warning)` | `error_code(feature)` → `(code, warning)` |
| An extrude "up to body" fails with no reason | Part of the profile lies outside the target body or over a cavity | `ray_cast` the profile boundary against the body before the feature (1000 rays per native call) |

### Folders: one per detail

```python
known = feature_index().ids()                 # first line of the script
...                                           # the step
made = [e['name'] for e in feature_index(refresh=True).entries if e['id'] not in known]
answer = group_features(made, 'Fog lamp L')   # the folder of the detail, made or added to
```

- A folder holds features that follow one another: SolidWorks makes none around features with others between
  them, and `group_features` then moves the others in with `ReorderFeature`. `moved` is expected when you add to
  the folder that ends the tree; anywhere else it means the features did not follow one another (made with
  `insert_at`): if `changes` lists changed bodies, restore the checkpoint.
- New features land after a folder that ends the tree, outside it, and every helper names its own feature
  (measured on SW2026 with `plane`, `curve`, `outline`, `extrude_checked`, `fillet`, an axis, a shell and
  `insert_and_pocket`). Folders rebuild nothing: on a 1478-feature part each walk for `made` took 1.3-1.7 s, a new
  folder 3.2 s, adding to it 2.6 s, a folder over 12 features in the middle 4.9 s, and the update stamp stayed.
- A folder is two tree entries of type `FtrFolder`: the folder and its end tag `<first name>___EndTag___`, which
  keeps the first name after a rename. Both show in `feature_index()`, `list_features` and `features_added`; skip
  them when you look for the last feature. Folder names share the feature names (`NAME_TAKEN`, any case).
  `get_feature_status` answers `FOLDER` with the features a folder holds (for its end tag: the folder it closes),
  never `DEAD`. `delete_features(["Fog lamp L"])` removes the folder and its end tag and keeps its features (an end
  tag alone: `FOLDER_END_TAG`); `suppress_features` of a folder takes what it holds along (`in_folders`).
- SolidWorks refuses to move a feature before one it depends on (`REFUSED`, `NOT_ALL_GROUPED`); a sketch absorbed
  by a feature moves with it. `MoveToFolder` is for folders of the Solid Bodies folder and answers False for
  feature folders.
- Moving older features up into a folder rebuilds everything after it and can change bodies it does not touch:
  one boss moved 60 features up on that part took 14 s and moved two other bodies by 0.08 and 0.79 mm. Only on the
  user's request, through `expert_tools` → `group_features` (it puts the checkpoint back on `GEOMETRY_CHANGED`),
  one detail at a time.
- Tidying a tree you did not build: save the part, read it once (`feature_index()` in a script with `post=[]`),
  show the user a map of folders over runs of features that already follow one another, then make them in one
  script with `checkpoint=true` and stop at the first answer with `moved`.
- A part with a shape program: its folders come from the program (`model.folder`, topic `folders`), and every
  create and edit makes them again from it. Since 6.46.0rc66 a folder made by hand no longer blocks an edit, but
  the next edit deletes a hand folder that has the name of a program folder and holds other features; put the
  folder into the program instead.
