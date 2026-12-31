"""
SolidworksMCP
---------------------
Main MCP server entry point with all tools.

Version: 6.22.0 (SolidWorks 2025/2026)
Live-tested on SW2026 SP2.1: transparency/colour fix confirmed; verified
constants SWBODYINTERSECT=15901/SWBODYADD=15903; CreateMeasure and the
Section View API are typed-only (FirstOffset/FirstReverseDirection,
CreateSectionView/RemoveSectionView).
Author: Samsaam Ali Baig

New in v6.36.0: feature_health (What's Wrong list, broken end-condition references, dangling sketch
relations in one call; summary in execute_python answers that change the tree); delete_features and
delete_feature delete exactly the named features with swDelete_Advanced and refuse when dependents
would break (DeleteSelection2 0 still took the features using a body along, and 3 meant children);
"Show errors every rebuild" is off while the server works, so no What's Wrong dialog blocks it.
New in v6.35.0: every tool refuses unknown arguments (nested expert arguments too) and renames a
few aliases (path -> filepath, tool -> name); checkpoints of a part (create_checkpoint,
list_checkpoints, restore_checkpoint, execute_python(checkpoint=true)); extrude end-condition codes
from swconst (up to surface was sent as offset from surface, offset as up to body); body_pairs up
to 32.
New in v6.34.0: STL meshes from SolidWorks itself (one 3MF of all bodies, split per body; STL of
the faces of a body as the fallback) instead of per-facet ITessellation reads, which are removed;
system STL options set once per export, journaled on disk and restored (also after a crash);
balanced CommandInProgress (SolidWorks counts it); Kiro as a long-wait client.
New in v6.32.0: compare_mesh findings beyond distances (turned faces,
moved creases, sub-tolerance offsets, accept, baseline), probe_reference for the reference mesh,
long waits for Claude Code as the client, short RUNNING and compact inspection answers, flat
schemas with argument repair, face colours (model.appearance, set_face_colors, coloured export,
guarded MaterialPropertyValues writes), draft predictions (disconnected unions, oversized
fillets), body-pair fit checks, STL retessellation, model.copy/split, while and more math.
New in v6.22.0: valid trace geometry, shared native endpoints, verified raster rollback and preloaded verification runtime.
Previous: conditioned native curve expressions and persistent path-direction recovery.
Prior v6.14.0: compact tools, native inspection and validated model delivery.
Prior v6.13.0: durable request receipts, shared-owner UI watchdog and native file rollback.
Prior v6.8.0: extended native shapes, explicit Boolean dependencies, indexed feature lookup.
Prior v6.7.0 (native parameters and same-topology editing):
- Native global-variable bindings, dependent paths/frames, embedded persistent
  mappings, revision-checked definition edits and file-checkpoint rollback.
- Simplified bounded native equations and feature warning validation.

New in v6.6.0 (first shape-program batch):
- Python shape programs compile to native elliptical Loft, spatial circular
  Sweep, spherical-cap/Profile Revolve, and body Mirror in new documents.
- Shape tools return structured results plus inline model images.
- Cross-process writer exclusion, strict shape schemas, corrected ellipse
  coordinates and body Mirror marks.

New in v6.5.32:
- Parametric sketch creation reactivates the created feature after rebuild;
  working-view failures have dedicated structured error codes. Pixel-fit
  read-back normalizes physical desktop coordinates for newly tiled MDI views.
- Line-art consensus reports probability-band and centerline diagnostics, and
  oversized closed silhouettes can split into bounded curvature-seam NURBS.
- Native body capture/tessellation runs in a timeout- and cancellation-aware
  child process with durable stage/triangle diagnostics.
- Scoped cuts expose requested affected-region and connected-face bboxes;
  audited export bundles publish stage progress events.

New in v6.5.31:
- Active 2D sketches now use a read-back-verified Normal To state machine:
  already-correct views are stable no-ops, native command 169 is verified,
  and typed Orientation3 is a bounded fallback.
- Sketch creation, activation, and geometry mutation always invoke a verified
  Fit to Screen, even when the initial frame looks acceptable. Active sketch
  geometry is projected through IModelView.Transform and checked for pixel
  occupancy, centering, and clipping before success; flat-box zoom overshoot
  is corrected through Scale2 while preserving Translation3 centering before
  whole-document fallbacks.
- Relative runtime log paths are stored under the user's local application-data
  directory instead of beside tracked source files.

New in v6.5.30:
- The process-isolated watchdog now waits a bounded 750 ms for a newly
  disabled SolidWorks frame to publish owner-drawn Modify window details.
  Non-deferred failure screenshots are now actually persisted to disk.

New in v6.5.29:
- The isolated watchdog process starts from the actual MCP package root, so it
  is importable regardless of the server launcher's working directory; child
  stdout/stderr is retained in the per-job state directory for diagnostics.

New in v6.5.28:
- Async UI monitoring runs in a separate Python process by default, removing
  GIL coupling to blocking COM Invoke calls. A file-backed causal marker binds
  recovery to the expected COM method before whitelist action is allowed.

New in v6.5.27:
- Async submission starts the watchdog first and waits for a clean UI
  preflight handshake before allowing the COM worker to run, eliminating the
  startup race in which a script could block before monitoring was active.

New in v6.5.26:
- Watchdog polling no longer reads window titles or child controls while the
  SolidWorks UI thread is blocked. It first checks the verified HWND/PID via
  non-blocking window state and owner relations, then gathers full evidence.

New in v6.5.25:
- Async jobs record the exact start and name of each script-level com_get call;
  watchdog detection latency is measured from the causative COM call when its
  identity matches ui_guard.caused_by, excluding unrelated setup work.

New in v6.5.24:
- Async watchdog polling uses a fast top-level-window pass, records the actual
  detection instant, then performs one full child-control inspection for safe
  classification and evidence without charging inspection time as detection.

New in v6.5.23:
- The modal watchdog reuses only a still-valid, process-verified SolidWorks
  main HWND/PID pair, keeping repeated checks below the 500 ms acceptance
  boundary without weakening process identity checks.

New in v6.5.22:
- Modal detection verifies the likely SOLIDWORKS frame before scanning other
  processes, and watchdog screenshots defer PNG compression until after a
  positively identified Modify dialog is accepted.

New in v6.5.21:
- Selected-body STL and silhouette meshes use the official IBody2 /
  ITessellation API with explicit tolerances, deterministic binary/ASCII
  writers, and no selection, SaveAs dialog, or global preference mutation.
- SW2026 owner-drawn Modify windows are identified through the active-sketch
  frame context and may be accepted with Enter only after exact identity match.
- Native-mesh validation errors are classified as INVALID_PLAN and runtime
  tessellation failures as INVARIANT_FAILED instead of false COM mismatches.

New in v6.5.20:
- Native body silhouettes use an idempotent per-triangle pixel union, so
  coincident front/back STL faces cannot cancel through an even-odd fill rule.
- Native SLDPRT inspection searches a bounded structural prefix and waits for
  the asynchronous SW2026 SaveCopy disk flush before rejecting the file.
- Async UI watchdogs capture full-window evidence only on a detected problem,
  preserve causal/recovery telemetry, and expose blocked/timeouts as failures.

New in v6.5.19:
- STL system-toggle writes and restoration are verified by read-back because
  ISldWorks.SetUserPreferenceToggle is a void COM method.

New in v6.5.18:
- Body/reference comparison uses a projected union of deterministic selected-
  body STL triangles as the candidate silhouette. Shaded viewport pixels are
  retained only as independent visual evidence, never as native geometry.
- SW2026 native SLDPRT validation accepts the stable record-prefix family, and
  export naming accepts either STL basenames or explicit .stl leaf names.
- Dimension reports use the documented driving/driven enum, expose verified
  Modify-dialog preference restoration, and budget stops increment telemetry.
- New documents resolve the native SOLIDWORKS default-template preference;
  semantic capsule bounds and changed model-graph idempotency are deterministic.

New in v6.5.17:
- Expected geometric failures use REFERENCE_MISMATCH instead of a false COM
  error, and body/direct-sketch comparison isolates all native image and
  scientific libraries from the SOLIDWORKS COM process.
- Atomic export recognizes the variable SW2026 native SLDPRT header, verifies
  STEP solid-body/shell counts and STL-to-CAD bboxes, applies deterministic
  scoped STL units/quality/origin settings, and restores user preferences.
- SVG metadata includes document, configuration, sketch plane, transform and
  bbox while preserving native primitive/entity identity.

New in v6.5.16:
- Sketch/reference comparison exports native CAD geometry in COM, then runs
  OpenCV/NumPy/SciPy segmentation, rasterization, metrics, and artifacts in a
  timeout-controlled isolated worker.

New in v6.5.15:
- Screenshot readability analysis is pure Pillow and cannot lazily load the
  NumPy native-DLL stack inside the connected SOLIDWORKS COM process.

New in v6.5.14:
- Screenshot verification detects background-gradient-only SaveAs3 frames
  and falls back to a DPI-correct on-screen graphics-viewport crop.
- Section screenshots verify cleanup through GetSectionViewData("") and
  fail explicitly if the active Section View remains enabled.

New in v6.5.13:
- Double-ended through-all extrudes/cuts pass Sd=False with ThroughAll on
  both API ends; scoped cuts reacquire post-topology bodies and resolve
  feature/body name collisions explicitly with rollback metadata.

New in v6.5.12:
- Sketch/reference reverse-rasterization uses an explicit OpenCV even-odd
  fill rule and never loads GEOS/Shapely in the SolidWorks COM process.

New in v6.5.11:
- Scoped cuts preserve explicitly requested host-body names across feature
  creation and feature rename, with verified restoration or rollback.

New in v6.5.10:
- Sketch/create/export bounding boxes include directed partial-arc cardinal
  extrema and exact full-circle/rotated-ellipse extents.

New in v6.5.9:
- Extrude/cut results re-read body names after feature rename, preventing
  stale `new_bodies` references from breaking transactional body renames.

New in v6.5.8:
- Robust Shapely/GEOS insert-pocket offsets run in a bounded isolated process
  so native geometry loading cannot deadlock the SOLIDWORKS COM server.

New in v6.5.7:
- Dependency-free sweep path intersection gate avoids a GEOS/Shapely
  load deadlock after SOLIDWORKS COM is active.

New in v6.5.6:
- Transaction snapshots no longer call GetPersistReference3 for every feature
  and body. Names/indices are sufficient for rollback, while mass persistent-ID
  read-back can indefinitely block on a dirty SW2026 document after an
  interrupted feature operation. Snapshot/checkpoint/sweep preflight boundaries
  are logged before each COM-risk stage.

New in v6.5.5:
- Created sweep paths are quality-checked from declared geometry before COM;
  created profiles rely on the atomic sketch commit instead of an immediate
  blocking read-back. Standard-plane path/profile contact is preflighted.
- Transactions log every step boundary. Multibody inserts enforce closed,
  contiguous profiles, through-all scoped pockets by default, actual returned
  mating names and an explicit numerical clearance tolerance.
- Native geometry sampling preserves full circles and supports ellipses,
  three-point arcs and explicit B-splines. Calibrated sketch comparison now
  reverse-rasterizes separate nested contours/holes, attributes symmetric
  deviations to real CAD entities, and emits parse-verified SVG diagnostics.
- Export bundles stage beside every target, validate native SLDPRT/STEP/STL
  structure, hash-check every replacement and restore all prior targets on any
  commit failure. Body silhouette checks require metric scale and report
  segmentation confidence plus maximum-deviation zones.

New in v6.5.4:
- Full circles read back by SW2026 as arc segments with coincident endpoints
  are now intrinsically closed in sketch topology and sweep-profile checks.

New in v6.5.3:
- Circular swept members materialize a native circle sketch and use the
  documented profile Mark=1 plus path Mark=4 contract. The SW2026 special
  circular-profile branch is rejected because it can indefinitely block both
  legacy and ISweepFeatureData feature creation. Sweep COM stages are logged.

New in v6.5.2:
- Sweep creation uses the current ISweepFeatureData definition architecture
  and IFeatureManager.CreateFeature; the blocking InsertProtrusionSwept4 path
  is no longer called.

New in v6.5.1:
- Sweep paths are selected as their real sketch curves with Mark=4. Selecting
  the sketch feature container can block InsertProtrusionSwept4 on SW2026.

New in v6.5.0:
- High-level revolve, sweep, and clearance-insert patterns are atomic through
  body naming and strict faces/bbox/volume validation. Sweep supports created
  paths plus circular, native elliptical, and custom sketch profiles, with
  exact profile/path selection marks and sampled spline curvature checks.

New in v6.4.11:
- Geometry-only reverse-raster export explicitly skips sketch and segment
  constraint-status solver calls. Public diagnostic exports keep them enabled.

New in v6.4.10:
- Construction-only reference sketches skip GetConstrainedStatus because it
  invokes the SW2026 solver without a solve target and can block on composite
  equation-NURBS geometry. Exact read-back and reverse-raster remain mandatory.

New in v6.4.9:
- Construction-only reference sketches skip SolidWorks contour enumeration,
  which is inapplicable to construction geometry and can block SW2026 on a
  large composite equation-NURBS. Reverse-raster validation remains mandatory.

New in v6.4.8:
- Construction-reference contours are transported as one composite cubic
  NURBS per loop. SolidWorks-returned segments are matched back to source IDs,
  construction flags, and endpoints, avoiding per-spline COM parameterization.

New in v6.4.7:
- Image-fit splines are materialized as bounded explicit cubic NURBS before
  COM. Post-COM verification reads only persistent IDs, entity types,
  construction flags, and endpoints, avoiding SW2026's multi-minute curve
  parameterization calls while preserving strict reverse-raster validation.

New in v6.4.6:
- Post-COM validation bulk-reads exact parameters for every sketch spline with
  ISketch.GetSplineParams3, then performs strict adaptive de Boor sampling
  locally without hundreds of cross-process ICurve.Evaluate2 calls.

New in v6.4.5:
- Post-COM spline validation uses bounded adaptive ICurve.Evaluate2 sampling
  with measured chord error and a deadline check after every curve point.

New in v6.4.4:
- Post-COM spline validation uses strict SolidWorks ICurve.GetTessPts
  tessellation instead of costly full NURBS reconstruction, enforces a
  cooperative deadline, and budgets creation plus reverse-raster sampling.

New in v6.4.3:
- Construction-reference vector commits do not add redundant endpoint
  relations, and failed atomic sketch rollback closes the transaction-owned
  active sketch before verified deletion.

New in v6.4.2:
- Per-entity spline caps and an empirical nonlinear COM cost model prevent a
  single high-control periodic spline from blocking SolidWorks for minutes.
- Auto fitting compares predicted CAD import time as well as geometric error;
  image-anchor values are now discoverable in the tool schema.

New in v6.4.1:
- construction_reference stays auxiliary and is reverse-raster validated.
- The two-phase vector commit gates costly locked traces against the remaining
  synchronous COM budget before mutating the document.

New in v6.4.0:
- image_to_sketch output modes now have enforced geometry/constraint semantics.
- Explicit four-point homography rectification preserves a source-pixel to
  sketch transform; trace_as_is is confidence-capped and never presented as
  an orthographic reconstruction.
- Region validation reports perimeter change in addition to area and distance.

New in v6.3.3:
- Mutating vectorization reverse-rasterizes exported SolidWorks geometry and
  rolls back a commit that fails the original image-space quality gates.
- Arc export uses ISketchArc.GetRotationDir; inactive-sketch relation export
  falls back to ISketchRelationManager.

New in v6.3.2:
- locked_trace deduplicates implicit shared SketchPoints and safely skips only
  SolidWorks-rejected redundant automatic Fix relations.
- Failed sketch transactions verify feature-tree rollback before reporting it.

New in v6.3.1:
- Capability discovery avoids Torch import and recursive Hugging Face scans.
- Mixed open/closed line-art graphs validate topology independently.
- locked_trace fixes sliding line/arc endpoints after leaving AddToDB mode.

New in v6.3.0:
- Verified DexiNed + TEED line-art ensemble with packaged checksummed models
- Explicit all-visible, stroke-centerline and inner/outer/both stroke-edge modes
- Graph recovery, perturbation pruning, one-entity path fitting and line raster gates

New in v6.2.5:
- Thread explicit alpha_threshold into sub-pixel topology extraction
- Report the effective topology level and reject invalid contour levels

New in v6.2.4:
- Exact NURBS export through GetBCurveParams5 out-array handling
- Closed/periodic spline topology, de Boor sampling, bbox and SVG support

New in v6.2.3:
- Normalize EditRebuild3 through the property/method COM adapter on SW2026

New in v6.2.2:
- Live-verified periodic B-spline commit through ISplineParamData on SW2026
- SolidWorks-native periodic knot/control layout with SciPy round-trip sampling

New in v6.2.1:
- Hardened isolated vector-worker launch with no stdin, unbuffered I/O,
  bytecode disabled, and durable stage diagnostics on timeout

New in v6.2.0:
- Complexity-bounded periodic B-spline optimizer for clean editable traces
- Hard fit/control-point budgets and explicit simplification strategy controls

New in v6.1.1:
- Two-phase image vectorization: killable GPU worker, then vector-only COM commit
- Hard analysis timeout before any SolidWorks mutation

New in v6.1.0:
- GPU silhouette tracing with SAM 2.1 Hiera Large and ViTMatte
- Explicit trace/component modes and auditable approximation presets
- Independent boundary, perturbation, primitive-fit, and reverse-raster gates

New in v6.0.0:
- Transaction/checkpoint/rollback, idempotency, budgets and telemetry
- Atomic parametric sketches, batch dimensions and DOF diagnostics
- Deterministic image_to_sketch with reverse-projection quality gates
- Vector geometry/SVG export and native comparison tools
- Bounded CAD plans, high-level patterns, export bundles and model DAGs
- Typed constants adapter and modal-dialog watchdog/recovery policy

New in v5.2.0 (see improvement.md P0/P1):
- set_body_transparency rewritten: VARIANT(VT_ARRAY|VT_R8) writes only
  (raw-list write corrupts appearance on SW2026), changes only index [7],
  verified read-back; new set_body_color
- Feature renames read back the ACTUAL name, auto-suffix on collision
- advanced_extrude/advanced_cut return feature_bbox + merged body names;
  guards expected_bbox / expected_merge_bodies (auto-rollback)
- sketch_contour validates closure (endpoint chain + closed contour count)
- New diagnostics tools: section_screenshot, probe_section,
  check_clearance, zoom_to, body_volume
- take_screenshot: zoom_to_bodies/zoom_bbox framing + unreadable-frame
  detector (dominant-tone histogram)

v5.0.0/v5.1.x history: typed IFeatureManager feature ops with GetFaces
auto-verification, Freeze Bar protection, ray probing, body tools,
sketch_contour, screenshots, async execution.
"""

import io
import math
import base64
import asyncio
import os
import numpy as np  # Load the native runtime before any STA connection to SolidWorks.
import sys
import json
import contextlib
import copy
import logging
import re
import subprocess
import traceback
import tempfile
import threading
import time
from typing import Dict
from pathlib import Path

# MCP imports
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent, ImageContent, CallToolResult, JSONRPCMessage, JSONRPCResponse

# Local imports
from .automation import SolidWorksAutomation
from . import __version__
from . import client_wait
from .automation.jobs import JobManager
from .automation.rebuild_dialogs import (suppress as suppress_rebuild_dialogs,
                                         restore as restore_rebuild_dialogs)
from .automation.com_utils import (com_get, typed, select_by_id2,
                                   select_by_ray, get_modeler,
                                   detect_modal_dialog, get_typed_module)
from .constants import SwErrors
from .config import get_config, save_config
from .utils import get_solidworks_info, set_default_unit
from .tool_registry import (NEW_TOOLS, NEW_TOOL_NAMES, MUTATING_TOOLS,
                            FIRST_GEOMETRY_TOOLS, augment_tool_schemas,
                            dispatch_new_tool)
from .automation.runtime import enrich_legacy_error
from .automation.assembly_support import assembly_gate
from .shape_tools import SHAPE_TOOL_NAMES
from .schema_portability import portable_tool, schema_profile
from .automation.shape_service import SHAPE_INSTRUCTIONS
from .automation.session_lease import SessionLease, SessionBusy, SessionQuarantined
from .automation.sta_executor import (StaExecutor, failure, sync_wait_limit, max_wait_limit,
                                     long_wait_default)
from .automation.request_execution import execute_request, request_spec
from .automation.request_journal import RequestConflict, RequestJournal
from .automation.sta_watchdog import StaWatchdog, validate_policy
from .error_actions import attach_recovery
from .build_info import server_state
from .automation.session_identity import solidworks_memory, process_snapshot
from .session_trace import SessionTrace, session_report
from .automation.runtime import default_state_dir

# Configure logging
config = get_config()


def _resolve_log_file(configured_path: str) -> Path:
    """Resolve relative log names outside the source checkout."""
    candidate = Path(configured_path).expanduser()
    if candidate.is_absolute():
        return candidate
    runtime_root = Path(
        os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    ) / "SolidworksMCP"
    return runtime_root / candidate


LOG_FILE = _resolve_log_file(config.log_file)

try:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    _log_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')
except OSError:
    LOG_FILE = Path(tempfile.gettempdir()) / "SolidworksMCP" / Path(
        config.log_file).name
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    _log_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')

logging.basicConfig(
    level=config.get_log_level_int(),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[_log_handler]
)
logger = logging.getLogger("SolidworksMCP")

# ============================================================================
# Global Instances
# ============================================================================

sw_automation = SolidWorksAutomation()
job_manager = JobManager()  # Legacy diagnostic helpers only; MCP jobs use the STA owner.
cad_executor = StaExecutor()
# One tool call never blocks longer than this; the operation itself keeps running.
SYNC_WAIT_SEC = sync_wait_limit()
# Clients known to keep a tool call open for minutes wait this long by default (wait_operation and
# the first call of a long operation); any client may ask for up to MAX_WAIT_SEC with wait_sec.
MAX_WAIT_SEC = max(SYNC_WAIT_SEC, max_wait_limit())
LONG_WAIT_SEC = min(MAX_WAIT_SEC, long_wait_default())
# Clients that keep a tool call open for minutes, by clientInfo.name (get_executor_status shows it).
# claude-code (the Claude Code CLI, also inside the desktop app's Code tab when the server is
# registered in Claude Code's own MCP config) holds a call up to MCP_TOOL_TIMEOUT or the per-server
# "timeout" (default 1e8 ms) and aborts a silent stdio call after 30 min; progress notifications,
# sent here every 10 s, reset that idle timer (checked in Claude Code 2.1.321). The desktop app's
# MCP bridge (clientInfo local-agent-mode-<server>) has waits of its own by the version of the app:
# client_wait. Kiro (clientInfo kiro, checked in the
# kiro-agent extension of Kiro IDE 1.5.49, MCP client 0.66.123) calls every MCP tool with a request
# timeout of 86 400 000 ms (24 h) and sends no progress token, so a whole build or export fits one
# call. SOLIDWORKS_MCP_LONG_WAIT_CLIENTS adds names; SOLIDWORKS_MCP_LONG_WAIT=0 turns long waits
# off for every client.
DEFAULT_LONG_WAIT_CLIENTS = {'claude-code', 'kiro'}
# What known long-wait clients allow for one call (get_executor_status client.transport).
LONG_WAIT_CLIENT_FACTS = {
    'claude-code': {'call_limit': 'minutes', 'progress_extends_idle_timeout': True},
    'kiro': {'call_limit_sec': 86400, 'progress_extends_call': False,
             'measured': 'kiro-agent MCP client: tools/call timeout 864e5 ms, no progress token'},
}
LONG_WAIT_CLIENTS = DEFAULT_LONG_WAIT_CLIENTS | {
    name.strip().lower() for name in os.environ.get('SOLIDWORKS_MCP_LONG_WAIT_CLIENTS', '').split(',')
    if name.strip()}
# Long operations publish their phase for RUNNING answers; resolved late for test patching.
sw_automation._runtime.progress_sink = lambda stage: cad_executor.report_stage(stage)
cad_executor.before_running = sw_automation._runtime.heartbeat


def _solidworks_facts():
    """COM-free facts of SolidWorks for a RUNNING answer.

    On the car body an agent left the server seven times in one operation (PowerShell Get-Process, its own window list)
    to tell work from a hang; a real hang answered stage "running" and progress null at its 1065th second. A dialog
    blocks the window (the main frame is disabled); a hung window does not answer WM_NULL within a second.
    """
    from .automation.com_utils import detect_modal_dialog
    state = detect_modal_dialog(include_controls=True) or {}
    facts = {}
    blocking = [item for item in state.get('window_details') or [] if isinstance(item, dict) and item.get('blocking')]
    if blocking:
        facts['dialogs'] = [{key: item.get(key) for key in ('title', 'classification', 'buttons') if item.get(key)}
                            for item in blocking[:3]]
    elif state.get('dialogs'):
        facts['dialogs'] = [{'title': title} for title in state['dialogs'][:3]]
    hwnd = state.get('main_window_hwnd')
    if hwnd:
        facts['responding'] = _window_answers(hwnd)
    if state.get('main_window_enabled') is False:
        facts['main_window_enabled'] = False
    return facts or None


def _window_answers(hwnd, timeout_ms=1000):
    """Whether a window answers WM_NULL within timeout_ms (SendMessageTimeout, SMTO_ABORTIFHUNG); None if unknown."""
    try:
        import ctypes
        from ctypes import wintypes
        result = ctypes.c_size_t(0)
        answered = ctypes.windll.user32.SendMessageTimeoutW(wintypes.HWND(int(hwnd)), 0, 0, 0, 0x0002,
                                                             int(timeout_ms), ctypes.byref(result))
        return bool(answered)
    except Exception:
        return None


cad_executor.running_facts = _solidworks_facts

FORCE_STUCK_SEC = 300.


def _session_owner():
    try:
        from .automation.session_owner import live_owner, public
        return public(live_owner())
    except Exception:
        return None


def _leased_by_other(token):
    """R5: the public record of a session lease another token holds, or None."""
    try:
        from .automation.session_owner import holds
        return holds(token)
    except Exception:
        return None


def _leased_failure(token):
    owner = _leased_by_other(token)
    return failure('SESSION_LEASED', f"SolidWorks is leased by {owner['label']!r} for {owner['expires_in_sec']} s "
                   'more: restart_solidworks waits for its release (or pass its lease_token)', owner=owner)


def _lease_refusal(name, arguments, token):
    """The refusal of a call that changes documents while another session holds the
    lease, or None. A create went through during a lease of a parallel session and its answer said nothing of it."""
    from .automation.lease_work import needs_lease, refusal_text
    if not needs_lease(name, _is_effectively_mutating(name, arguments)):
        return None
    owner = _leased_by_other(token)
    if owner is None:
        return None
    return failure('SESSION_LEASED', refusal_text(name, owner), owner=owner, tool=name, request_executed=False)


LEASE_POLL_SEC = .5


async def _wait_for_lease(arguments):
    """session_lease(action='acquire', wait_sec=...) waits for the end of another lease and of the operation
    that runs, outside the CAD queue; the client hears from it every HEARTBEAT_SEC."""
    from .automation.lease_work import acquire_step, forget_opened
    wanted = float(arguments.get('wait_sec') or 0)
    limit = min(wanted, _wait_limit())
    started, sent, last_sent, taken = time.monotonic(), 0, 0., None
    while True:
        finished, answer = await asyncio.to_thread(acquire_step, arguments, taken)
        if answer.get('ok') and taken is None:
            taken = {key: value for key, value in answer.items() if key != 'running_now'}
            await asyncio.to_thread(forget_opened)
        waited = time.monotonic() - started
        if finished or waited >= limit:
            break
        if waited - last_sent >= HEARTBEAT_SEC:
            sent, last_sent = sent + 1, waited
            await _tell_waiting(sent, answer, waited)
        await asyncio.sleep(min(LEASE_POLL_SEC, max(.01, limit - waited)))
    answer = {**answer, 'waited_sec': round(waited, 1)}
    if not answer.get('ok') and wanted > limit:
        answer['repeat'] = (f'This client ends a call after about {limit:g} s: call session_lease again with the same '
                            'arguments to go on waiting')
    return sw_automation.lease_answer(answer)


async def _tell_waiting(sent, answer, waited):
    """A progress notification of a waiting acquire; without a request context (a direct call) nothing."""
    try:
        context = server.request_context
        token = getattr(context.meta, 'progressToken', None) if context.meta else None
        if token is not None:
            owner = answer.get('owner') or {}
            await context.session.send_progress_notification(token, sent, None, message=json.dumps(
                {'stage': 'waiting_for_the_lease' if not answer.get('ok') else 'waiting_for_the_operation',
                 'owner': owner.get('label'), 'expires_in_sec': owner.get('expires_in_sec'),
                 'waited_sec': round(waited, 1)}))
    except Exception:
        return


def _stuck_signs(min_stuck_sec, samples=2):
    """R1: the facts that tell a hung SolidWorks from a long honest operation, and the verdict.

    Stuck: the running operation has gone min_stuck_sec without progress and SolidWorks does not answer its window
    (sampled twice), used no CPU for that long or a dialog holds it (the live acceptance of 13.12.2026: a message box
    held the call, and an idle SolidWorks never advanced its CPU time; neither counted, so neither hang could be
    ended). Without a running operation: the window does not answer or a dialog blocks it (the queue is free, so
    restart_solidworks without force can be tried first otherwise).
    """
    sample = getattr(cad_executor, 'before_running', None)
    if sample is not None:
        # A fresh CPU sample: the last one is only as recent as the last answer that waited on the operation.
        try:
            sample()
        except Exception:
            pass
    active = cad_executor.active_facts()
    facts = {}
    for index in range(samples):
        facts = _solidworks_facts() or {}
        if facts.get('responding') is not False:
            break
        if index + 1 < samples:
            time.sleep(1.)
    signs = {'operation': active, 'solidworks': facts, 'min_stuck_sec': min_stuck_sec}
    hung_window = facts.get('responding') is False
    held = bool(facts.get('dialogs')) or facts.get('main_window_enabled') is False
    if active:
        quiet = float(active.get('seconds_without_progress') or 0.)
        cpu_quiet = active.get('seconds_without_cpu')
        idle = cpu_quiet is not None and float(cpu_quiet) >= min_stuck_sec
        stuck = (float(active.get('elapsed_sec') or 0.) >= min_stuck_sec and quiet >= min_stuck_sec
                 and (hung_window or idle or held))
    else:
        stuck = hung_window or bool(facts.get('dialogs'))
    signs['stuck'] = bool(stuck)
    return signs


def _force_restart(arguments):
    """R1: end a SolidWorks that stopped answering, outside the STA queue, and free the queue.

    restart_solidworks without force waits in the queue behind the call it should end (03.12: a broken external
    reference held SolidWorks for 21+ minutes and the restart answered CAD_SESSION_BUSY). Returns (answer, paths to
    open again, active path) after the process ended, or (refusal, None, None).
    """
    from .automation.session_identity import known_documents, solidworks_processes as current_processes
    from .automation.session_restart import end_processes
    unconditional = arguments.get('unconditional', False) is True
    min_stuck = arguments.get('min_stuck_sec', FORCE_STUCK_SEC)
    if isinstance(min_stuck, bool) or not isinstance(min_stuck, (int, float)) or not 30 <= min_stuck <= 7200:
        return failure('INVALID_ARGUMENT', 'min_stuck_sec is 30 to 7200'), None, None
    if unconditional and arguments.get('discard_unsaved') is not True:
        return failure('INVALID_ARGUMENT', 'unconditional=true ends SolidWorks without signs of a hang and loses '
                       'its unsaved work: pass discard_unsaved=true with it'), None, None
    signs = _stuck_signs(float(min_stuck))
    if not unconditional and not signs['stuck']:
        active = signs['operation']
        message = ('SolidWorks shows no sign of a hang: ' + (
            f"{active['tool']} has run {round(active['elapsed_sec'])} s, {round(active['seconds_without_progress'])} s "
            f"without progress (needs {round(min_stuck)} s with a window that does not answer, a dialog that holds it "
            "or no CPU time)"
            if active else 'no operation runs and its window answers; use restart_solidworks without force'))
        return failure('NOT_STUCK', message, **signs, recommended_actions=(
            [{'tool': 'wait_operation', 'why': 'The operation is still working', 'arguments': {
                'operation_id': active['operation_id']}}] if active else
            [{'tool': 'expert_tools', 'why': 'An ordinary verified restart', 'arguments': {
                'action': 'call', 'name': 'restart_solidworks', 'arguments': {'save_unsaved': True}}}])), None, None
    active = signs['operation'] or {}
    processes = active.get('solidworks_processes') or current_processes()
    known = known_documents()
    paths = list(known['paths'])
    hint = active.get('document_hint')
    if isinstance(hint, str) and hint.lower().endswith(('.sldprt', '.sldasm', '.slddrw')) and os.path.isfile(hint):
        paths.append(hint)
    ended, alive = end_processes(processes)
    if alive:
        return failure('SOLIDWORKS_EXIT_TIMEOUT', 'The SolidWorks process could not be ended', ended=ended,
                       still_running=alive, **signs), None, None
    reset = cad_executor.force_reset('SOLIDWORKS_TERMINATED')
    return ({'success': True, 'message': 'SolidWorks was ended', 'error_code': 0, 'error_name': 'swSuccess',
             'data': {'ended_pids': ended, 'operation': reset, 'signs': signs}},
            paths, known['active'] or (hint if hint in paths else None))
# One JSON line per tool call (sizes and outcomes only); SOLIDWORKS_MCP_TRACE=0 keeps it in memory.
session_trace = SessionTrace(None if os.environ.get('SOLIDWORKS_MCP_TRACE') == '0'
                             else default_state_dir() / 'sessions')
# Mutations record their checkpoint in the session journal for recovery.
sw_automation._runtime.journal_sink = lambda **facts: cad_executor.annotate(**facts)
server = Server("SolidworksMCP", version=__version__, instructions=SHAPE_INSTRUCTIONS)
# D7: how views travel in an answer. The car body session got every render inline and its log grew to about 600 MB,
# with several context compactions: thumbnails (at most THUMBNAIL_PX on the long side) are the default, the full
# images (at most INLINE_PX) come on request, paths only for clients without image input.
IMAGE_MODES = ('paths', 'thumbnails', 'inline')
DEFAULT_IMAGE_MODE = 'thumbnails'
THUMBNAIL_PX = 256
INLINE_PX = 1400
IMAGE_TOOLS = {'execute_model_code', 'observe_model', 'compare_reference', 'compare_mesh', 'section_reference',
               'probe_reference', 'probe_model', 'measure_reference', 'take_screenshot', 'section_screenshot',
               'drive_mate', 'solve_camera', 'overlay_model', 'blueprint'}
# No "default" key on purpose: a client that fills declared defaults in would override SOLIDWORKS_MCP_RETURN_IMAGES.
RETURN_IMAGES = {"type": "string", "enum": list(IMAGE_MODES),
                 "description": "thumbnails 256 px (default), inline full size, or paths"}
# execute_python(checkpoint=true): a copy of the active part before the script runs (A2).
PYTHON_CHECKPOINT = {"type": "boolean", "default": False,
                     "description": "Copy the active saved part to a checkpoint before the script runs; a failed "
                                    "script names restore_checkpoint with its id in recommended_actions"}


# ============================================================================
# Tool Definitions
# ============================================================================

# The schema used to add document_path to every mutating tool with "without
# them (idempotency_key, plan_id) it is not used and the tool works on the active document": agents passed it,
# and close_document, save_document and export_file then worked on another document (a part saved under the path
# of an assembly, the wrong part closed). The argument now always works: the server activates the document before
# the tool runs and refuses the call when it did not become active (_activate_document_path); close_document
# closes the document of that path without activating it.
# Tools that make, open or restart documents name no existing target: they take no document_path.
DOCUMENT_TARGETLESS_TOOLS = {"open_document", "create_new_part", "create_new_assembly", "import_file",
                             "restart_solidworks", "recover_environment", "restore_checkpoint",
                             # They name their documents themselves, several of them.
                             "set_part_color", "export_print_set"}
# Read-only document tools that take document_path from the server too (they are not in MUTATING_TOOLS).
SERVER_TARGETED_READS = {"get_document_info"}
# A receipt of close_document would read the closed document again (and so open it): no idempotency_key.
UNKEYED_DOCUMENT_TOOLS = {"close_document"}
# Filled by _all_tools: the tools whose document_path the server serves.
SERVER_TARGETED_TOOLS = set()
# Tools addressed by document_path that leave the active document as they found it.
DOCUMENT_PATH_RESTORES = {"save_document", "export_file", "get_document_info", "export_bundle"}
DOCUMENT_PATH_GENERIC = ("Absolute path of the saved document the call works on: the server opens or activates it "
                         "first and refuses the call (DOCUMENT_MISMATCH, nothing done) when it does not become the "
                         "active document. Omitted: the active document. Required with idempotency_key or plan_id")
DOCUMENT_PATH_DESCRIPTION = {
    "close_document": "Absolute path of the open document to close; it is not activated, and the active document "
                      "stays active unless it is this one. A path that is not open is refused (DOCUMENT_NOT_OPEN, "
                      "nothing closed). Omitted: the active document",
    "save_document": "Absolute path of the open document to save in place; the server activates it first and gives "
                     "the active document back afterwards. With filepath: this document is saved as filepath. "
                     "Omitted: the active document",
    "export_file": "Absolute path of the saved document to export; the server opens or activates it first and gives "
                   "the active document back afterwards. Omitted: the active document",
    "get_document_info": "Absolute path of the document to describe; the server opens or activates it first and gives "
                         "the active document back afterwards. Omitted: the active document",
}


def _all_tools() -> list[Tool]:
    """List all available SolidWorks tools"""
    tools = [
        # -------------------- Connection --------------------
        Tool(
            name="connect_solidworks",
            description="Connect to SolidWorks (launches it if needed). Disables "
                        "the Freeze Bar and reports any modal dialog. Most other "
                        "tools auto-connect, so calling this is optional.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="get_solidworks_info",
            description="Get SolidWorks installation information.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="get_environment_status",
            description="Diagnostics: connection, active doc, typed makepy "
                        "module availability, freeze-bar state, modal dialog.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),

        # -------------------- Documents --------------------
        Tool(
            name="create_new_part",
            description="Create a new part document.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="create_new_assembly",
            description="Create a new assembly document.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="open_document",
            description="Open an existing SolidWorks document, silently by default: a part with external references opens without the \"Open External Referenced documents\" dialog. Shape tools that take document_path open or activate that part themselves (silently too).",
            inputSchema={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Path to file"},
                    "external_references": {"type": "string", "enum": ["skip", "load", "ask"], "default": "skip",
                                            "description": "skip: referenced documents stay closed (no dialog); load: "
                                                           "they are loaded in memory (no dialog); ask: the "
                                                           "SolidWorks dialogs as before"}
                },
                "required": ["filepath"]
            }
        ),
        Tool(
            name="save_document",
            description='Save the active document, or the open document of document_path, in place; filepath saves it '
                        'as a copy (Save As). A filepath with the extension of another document type (a part as '
                        '.SLDASM) or the file of another open document is refused (INVALID_TARGET, nothing saved). '
                        'The answer names the document saved.',
            inputSchema={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Save As path (optional): a copy under this name"}
                },
                "required": []
            }
        ),
        Tool(
            name="close_document",
            description='Close the active document, or the open document of document_path (found by its path, not activated); save=false discards unsaved changes. The answer names the document closed and whether it had unsaved changes (was_dirty). Reopen the saved file only when an intentional rollback is needed.',
            inputSchema={
                "type": "object",
                "properties": {
                    "save": {"type": "boolean", "default": False, "description": "Save before closing"}
                },
                "required": []
            }
        ),
        Tool(
            name="get_document_info",
            description='Read the title, type, path and feature/body counts of the active document (or of document_path). Use get_model_context for shape-program parameters and revision.',
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="list_open_documents",
            description="List all open documents.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),

        # -------------------- Sketch --------------------
        Tool(
            name="create_sketch",
            description="Create a new sketch on a standard plane (Front/Top/Right), "
                        "including localized or renamed planes, with geometrically verified "
                        "Normal To and Fit to Screen. Resolves native RefPlane features in "
                        "tree order and selects the feature directly; selection diagnostics "
                        "include the resolved name and method.",
            inputSchema={
                "type": "object",
                "properties": {
                    "plane": {"type": "string", "enum": ["Front", "Top", "Right"],
                              "default": "Front", "description": "Plane to sketch on"}
                },
                "required": []
            }
        ),
        Tool(
            name="create_sketch_on_face",
            description="Create a sketch on an existing body face, picked by a 3D "
                        "point that must lie ON that face (user units, mm default). "
                        "Applies verified Normal To and Fit to Screen.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x": {"type": "number", "default": 0},
                    "y": {"type": "number", "default": 0},
                    "z": {"type": "number", "default": 0},
                    "unit": {"type": "string", "description": "Unit (mm, inch, m)"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_line",
            description='Draw in the active sketch using sketch-local 2D coordinates and user units. For model-space contours use sketch_contour. Automatically verifies Normal To and Fit.',
            inputSchema={
                "type": "object",
                "properties": {
                    "x1": {"type": "number", "default": 0},
                    "y1": {"type": "number", "default": 0},
                    "x2": {"type": "number", "default": 100},
                    "y2": {"type": "number", "default": 0},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_circle",
            description="Draw a circle in the active sketch (sketch-local 2D "
                        "coords, user units) with verified Normal To / Fit.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x": {"type": "number", "default": 0},
                    "y": {"type": "number", "default": 0},
                    "radius": {"type": "number", "default": 25},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_rectangle",
            description="Draw a rectangle in the active sketch (sketch-local 2D "
                        "coords, user units) with verified Normal To / Fit.",
            inputSchema={
                "type": "object",
                "properties": {
                    "x1": {"type": "number", "default": -50},
                    "y1": {"type": "number", "default": -25},
                    "x2": {"type": "number", "default": 50},
                    "y2": {"type": "number", "default": 25},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_arc",
            description="Draw an arc by center and angles in the active sketch "
                        "(sketch-local 2D coords) with verified Normal To / Fit.",
            inputSchema={
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "default": 0},
                    "cy": {"type": "number", "default": 0},
                    "radius": {"type": "number", "default": 25},
                    "start_angle": {"type": "number", "default": 0},
                    "end_angle": {"type": "number", "default": 90},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="draw_polygon",
            description="Draw a regular polygon in the active sketch (sketch-local "
                        "2D coords) with verified Normal To / Fit.",
            inputSchema={
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "default": 0},
                    "cy": {"type": "number", "default": 0},
                    "radius": {"type": "number", "default": 25},
                    "sides": {"type": "integer", "default": 6},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="sketch_contour",
            description='Draw model-space line/arc/centerline segments in a sketch; coordinates use user units. plane or face_ray creates the sketch. Checks closure and self-intersection; close=false permits an open chain. Automatically verifies Normal To and Fit.',
            inputSchema={
                "type": "object",
                "properties": {
                    "plane": {"type": "string", "enum": ["Front", "Top", "Right"],
                              "description": "Plane to create sketch on (if no active sketch)"},
                    "face_ray": {"type": "object",
                                 "description": "{'origin':[x,y,z],'direction':[dx,dy,dz]} to sketch on a face",
                                 "properties": {
                                     "origin": {"type": "array", "items": {"type": "number"}},
                                     "direction": {"type": "array", "items": {"type": "number"}}}},
                    "segments": {"type": "array",
                                 "description": "Segments in MODEL coords. line: {type,start[x,y,z],end}. arc: {type,center,start,end,direction}. centerline: {type,start,end} (construction/revolve axis)",
                                 "items": {"type": "object"}},
                    "add_to_db": {"type": "boolean", "default": True},
                    "close": {"type": "boolean", "default": True,
                              "description": "Expect a closed contour and error if it is not (false = partial chain, skip strict check)"},
                    "unit": {"type": "string"}
                },
                "required": ["segments"]
            }
        ),

        # -------------------- Basic Features --------------------
        Tool(
            name="extrude_sketch",
            description="DEPRECATED - use advanced_extrude. Legacy Boss-Extrude "
                        "(Blind/MidPlane only), NO Freeze Bar guard and NO result "
                        "verification (can silently leave a dead/frozen feature). "
                        "Depth in user units (mm default).",
            inputSchema={
                "type": "object",
                "properties": {
                    "depth": {"type": "number", "default": 10},
                    "both_directions": {"type": "boolean", "default": False},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="cut_extrude",
            description="DEPRECATED - use advanced_cut. Legacy Cut-Extrude "
                        "(Blind/ThroughAll only), NO feature scope (damages other "
                        "bodies in multibody parts), NO Freeze Bar guard, NO "
                        "verification. Depth in user units (mm default).",
            inputSchema={
                "type": "object",
                "properties": {
                    "depth": {"type": "number", "default": 10},
                    "through_all": {"type": "boolean", "default": False},
                    "both_directions": {"type": "boolean", "default": False},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="advanced_extrude",
            description='Create a verified Boss-Extrude with explicit start/end conditions. merge=false creates a separate body; ray references require visible faces. depth is the offset for offset_from_surface. expected_bbox/expected_merge_bodies guard placement; auto_flags resolves supported direction flags.',
            inputSchema={
                "type": "object",
                "properties": {
                    "sketch_name": {"type": "string", "description": "Profile sketch (last sketch if omitted)"},
                    "end_condition": {"type": "string", "default": "blind"},
                    "depth": {"type": "number", "default": 10,
                              "description": "Depth (or offset distance for offset_from_surface)"},
                    "direction_flip": {"type": "boolean", "default": False},
                    "offset_reverse": {"type": "boolean", "default": False},
                    "translate_surface": {"type": "boolean", "default": False},
                    "merge": {"type": "boolean", "default": True,
                              "description": "Merge result (False = new body)"},
                    "start_condition": {"type": "string", "default": "sketch_plane"},
                    "start_offset": {"type": "number", "default": 0},
                    "flip_start_offset": {"type": "boolean", "default": False},
                    "ref_face_ray": {"type": "object", "description": "Ray to pick end-condition reference face (Mark=1)"},
                    "start_face_ray": {"type": "object", "description": "Ray to pick start-condition reference face (Mark=32)"},
                    "feature_name": {"type": "string",
                                     "description": "Rename the created feature. ACTUAL name is returned (auto-suffix _2 on collision + warning)"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "auto_flags": {"type": "boolean", "default": False,
                                   "description": "Try flag combinations (direction_flip/offset_reverse/flip_start) and pick the one that yields a live feature"},
                    "expected_bbox": {"type": "object",
                                      "description": "Guard zone {'min':[x,y,z],'max':[x,y,z],'tolerance':0.5} in user units: if the created feature's bbox falls outside, it is rolled back with an error. Combine with auto_flags to search for the combo landing in the right zone"},
                    "expected_merge_bodies": {"type": "array", "items": {"type": "string"},
                                              "description": "Bodies ALLOWED to be swallowed by the merge; if any other body merges, the feature is rolled back with an error"},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="advanced_cut",
            description='Create a verified Cut-Extrude; scope_bodies confines multibody cuts. Ray references require visible faces; auto_flags resolves supported direction flags. expected_bbox guards the affected region and expected_merge_bodies guards scope. Distances use user units.',
            inputSchema={
                "type": "object",
                "properties": {
                    "sketch_name": {"type": "string"},
                    "end_condition": {"type": "string", "default": "blind"},
                    "depth": {"type": "number", "default": 10},
                    "direction_flip": {"type": "boolean", "default": False},
                    "offset_reverse": {"type": "boolean", "default": False},
                    "translate_surface": {"type": "boolean", "default": False},
                    "start_condition": {"type": "string", "default": "sketch_plane"},
                    "start_offset": {"type": "number", "default": 0},
                    "flip_start_offset": {"type": "boolean", "default": False},
                    "ref_face_ray": {"type": "object"},
                    "start_face_ray": {"type": "object"},
                    "scope_bodies": {"type": "array", "items": {"type": "string"},
                                     "description": "Body names to limit the cut to (Mark=8)"},
                    "normal_cut": {"type": "boolean", "default": False},
                    "optimize_geometry": {"type": "boolean", "default": False},
                    "feature_name": {"type": "string",
                                     "description": "Rename the created feature. ACTUAL name is returned (auto-suffix _2 on collision + warning)"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "auto_flags": {"type": "boolean", "default": False,
                                   "description": "Try flag combinations and pick the one that yields a live feature"},
                    "expected_bbox": {"type": "object",
                                      "description": "Guard zone {'min':[x,y,z],'max':[x,y,z],'tolerance':0.5} in user units: a scoped cut checks the newly affected profile/sweep region instead of the full connected face grid; violation rolls back"},
                    "expected_merge_bodies": {"type": "array", "items": {"type": "string"},
                                              "description": "Bodies ALLOWED to be merged/swallowed; any other merged body rolls the feature back with an error"},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="fillet_edges",
            description="Constant-radius fillet. Edges are picked by rays "
                        "(edge_rays, hit only VISIBLE bodies) or must be "
                        "pre-selected. Radius in user units (mm default). "
                        "Auto-verifies (GetFaces) and deletes dead features. In a shape "
                        "program use model.fillet: it belongs to the program and survives edits.",
            inputSchema={
                "type": "object",
                "properties": {
                    "radius": {"type": "number", "default": 2},
                    "edge_rays": {"type": "array",
                                  "description": "Rays selecting edges: [{'origin':[x,y,z],'direction':[dx,dy,dz]}]",
                                  "items": {"type": "object"}},
                    "feature_name": {"type": "string"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="chamfer_edges",
            description="Distance-angle chamfer. Edges picked by rays (edge_rays, "
                        "hit only VISIBLE bodies) or pre-selected. distance in user "
                        "units, angle in degrees. Auto-verifies the result. In a shape "
                        "program use model.chamfer.",
            inputSchema={
                "type": "object",
                "properties": {
                    "distance": {"type": "number", "default": 2},
                    "angle": {"type": "number", "default": 45},
                    "edge_rays": {"type": "array",
                                  "description": "Rays selecting edges",
                                  "items": {"type": "object"}},
                    "feature_name": {"type": "string"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="revolve_boss",
            description="Revolve a profile sketch into a solid (FeatureRevolve2), or cut=true "
                        "to remove material. The sketch must contain a centerline (sketch_contour type "
                        "'centerline') or provide axis_name (a reference axis). angle in degrees "
                        "(360=full); thin_thickness in user units. Auto-verifies. In execute_python "
                        "revolve_checked checks the result against the profile (python_build).",
            inputSchema={
                "type": "object",
                "properties": {
                    "sketch_name": {"type": "string"},
                    "angle": {"type": "number", "default": 360},
                    "axis_name": {"type": "string", "description": "Axis entity name (else sketch centerline)"},
                    "reverse": {"type": "boolean", "default": False},
                    "merge": {"type": "boolean", "default": True},
                    "thin": {"type": "boolean", "default": False},
                    "thin_thickness": {"type": "number", "default": 1},
                    "cut": {"type": "boolean", "default": False,
                            "description": "Revolved cut instead of a boss (merge is ignored)"},
                    "feature_name": {"type": "string"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="shell",
            description="Hollow the body to a wall thickness, removing the faces "
                        "hit by face_rays (which hit only VISIBLE bodies). No "
                        "face_rays = closed hollow. thickness in user units. "
                        "Auto-verifies.",
            inputSchema={
                "type": "object",
                "properties": {
                    "thickness": {"type": "number", "default": 2},
                    "face_rays": {"type": "array",
                                  "description": "Rays selecting faces to remove",
                                  "items": {"type": "object"}},
                    "outward": {"type": "boolean", "default": False},
                    "feature_name": {"type": "string"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="reference_plane",
            description="Create a reference plane offset from a plane or planar "
                        "face (source by name, or source_ray to pick a face). "
                        "offset in user units (mm default).",
            inputSchema={
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Source plane/face name, e.g. 'Front Plane'"},
                    "source_ray": {"type": "object", "description": "Ray to pick a planar face"},
                    "offset": {"type": "number", "default": 10},
                    "reverse": {"type": "boolean", "default": False},
                    "feature_name": {"type": "string"},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="reference_axis",
            description="Create a reference axis (InsertAxis2) from defining "
                        "entities such as two planes.",
            inputSchema={
                "type": "object",
                "properties": {
                    "entity_names": {"type": "array",
                                     "description": "Entities 'name:type' (type PLANE/FACE/EDGE/VERTEX), e.g. ['Front Plane:PLANE','Right Plane:PLANE']",
                                     "items": {"type": "string"}},
                    "feature_name": {"type": "string"}
                },
                "required": ["entity_names"]
            }
        ),
        Tool(
            name="linear_pattern",
            description="Linear pattern of feature(s) along a direction (edge/axis "
                        "by ray or name). spacing in user units. NOTE: patterning a "
                        "lone base body (no cuts/bosses) does not materialize on "
                        "SW2026 - pattern the cut/boss feature instead. Auto-verifies. "
                        "In a shape program use model.pattern(count=, step=).",
            inputSchema={
                "type": "object",
                "properties": {
                    "seed_features": {"type": "array", "items": {"type": "string"}},
                    "direction_edge_ray": {"type": "object"},
                    "direction_entity": {"type": "string", "description": "Edge/axis/plane name for direction 1"},
                    "count": {"type": "integer", "default": 3},
                    "spacing": {"type": "number", "default": 20},
                    "reverse": {"type": "boolean", "default": False},
                    "count2": {"type": "integer", "default": 1},
                    "spacing2": {"type": "number", "default": 20},
                    "direction2_edge_ray": {"type": "object"},
                    "direction2_entity": {"type": "string"},
                    "reverse2": {"type": "boolean", "default": False},
                    "feature_name": {"type": "string"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": ["seed_features"]
            }
        ),
        Tool(
            name="circular_pattern",
            description="Circular pattern of feature(s) about an axis (axis_entity "
                        "name or axis_edge_ray). angle in degrees. Auto-verifies. "
                        "In a shape program use model.pattern(count=, axis=, center=).",
            inputSchema={
                "type": "object",
                "properties": {
                    "seed_features": {"type": "array", "items": {"type": "string"}},
                    "axis_entity": {"type": "string", "description": "Reference axis / circular edge name"},
                    "axis_edge_ray": {"type": "object"},
                    "count": {"type": "integer", "default": 4},
                    "angle": {"type": "number", "default": 360},
                    "equal_spacing": {"type": "boolean", "default": True},
                    "reverse": {"type": "boolean", "default": False},
                    "feature_name": {"type": "string"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": ["seed_features"]
            }
        ),
        Tool(
            name="mirror_feature",
            description="Mirror feature(s) or bodies about a plane/planar face "
                        "(mirror_plane name or mirror_face_ray). Provide "
                        "seed_features OR mirror_bodies. In a shape program use model.mirror.",
            inputSchema={
                "type": "object",
                "properties": {
                    "mirror_plane": {"type": "string", "description": "Mirror plane/face name, e.g. 'Right Plane'"},
                    "mirror_face_ray": {"type": "object"},
                    "seed_features": {"type": "array", "items": {"type": "string"}},
                    "mirror_bodies": {"type": "array", "items": {"type": "string"}},
                    "merge": {"type": "boolean", "default": True},
                    "feature_name": {"type": "string"},
                    "auto_verify": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="export_file",
            description="Export the active document, or the document of document_path, by extension: STEP, STL, "
                        "IGES, Parasolid (x_t, x_b), 3MF, SAT, WRL, PLY and others; the answer names the document "
                        "exported. A shape model is delivered with export_model (checked SLDPRT, STEP, STL).",
            inputSchema={
                "type": "object",
                "properties": {
                    "filepath": {"type": "string", "description": "Output path; extension selects format"}
                },
                "required": ["filepath"]
            }
        ),
        Tool(
            name="list_features",
            description="List all features in the model.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="delete_feature",
            description="Delete exactly one feature by name (delete_features with one name). Features "
                        "that depend on it refuse the call (DELETE_CASCADE_REFUSED, listed) unless "
                        "allow_cascade=true keeps them broken. delete_absorbed=true also removes its "
                        "sketch (else it stays as a sketch of its own). A checkpoint is taken first.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "delete_absorbed": {"type": "boolean", "default": False,
                                        "description": "Also delete absorbed sketches/features"},
                    "allow_cascade": {"type": "boolean", "default": False,
                                      "description": "Delete even though dependents stay broken"},
                    "checkpoint": {"type": "boolean", "default": True,
                                   "description": "Copy the part to a checkpoint first"}
                },
                "required": ["name"]
            }
        ),
        Tool(
            name="rename_feature",
            description="Rename a feature. Reads back the ACTUAL resulting name "
                        "(SolidWorks silently keeps the old name on collision); "
                        "on collision an auto-suffixed name (_2) is applied and "
                        "reported with a warning.",
            inputSchema={
                "type": "object",
                "properties": {
                    "old_name": {"type": "string"},
                    "new_name": {"type": "string"}
                },
                "required": ["old_name", "new_name"]
            }
        ),
        Tool(
            name="get_feature_status",
            description='Read feature type, suppression and owned face count. Zero faces alone does not prove failure for reference geometry, transforms or consumed upstream features.',
            inputSchema={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"]
            }
        ),

        # -------------------- Bodies --------------------
        Tool(
            name="list_bodies",
            description="List solid bodies: name, visibility, bbox, face count.",
            inputSchema={
                "type": "object",
                "properties": {
                    "include_hidden": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="show_body",
            description="Show a hidden body by name.",
            inputSchema={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"]
            }
        ),
        Tool(
            name="hide_body",
            description="Hide a body by name.",
            inputSchema={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"]
            }
        ),
        Tool(
            name="rename_body",
            description="Rename a solid body.",
            inputSchema={
                "type": "object",
                "properties": {
                    "old_name": {"type": "string"},
                    "new_name": {"type": "string"}
                },
                "required": ["old_name", "new_name"]
            }
        ),
        Tool(
            name="set_body_transparency",
            description='Set body transparency from 0 (opaque) to 1 (invisible), preserving colour; verified by read-back.',
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "transparency": {"type": "number", "default": 0.5}
                },
                "required": ["name"]
            }
        ),
        Tool(
            name="set_body_color",
            description='Appearance: colour whole bodies, optionally with transparency, preserving other material properties; one body (name, rgb) or many in one call (colors: {body: rgb}). rgb accepts 0-255, 0-1 when all values are at most 1, or "#rrggbb". Writes are VT_R8 arrays and read back. Face-level colours: set_face_colors; colours in the program: model.appearance.',
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "rgb": {"description": "[r,g,b] 0-255 (or 0-1) or \"#rrggbb\""},
                    "colors": {"type": "object", "additionalProperties": {"description": "[r,g,b] or \"#rrggbb\""},
                               "description": "Several bodies at once: {\"Torso\": [46,48,52], \"ChestPlate\": \"#4e7db6\"}"},
                    "transparency": {"type": "number",
                                     "description": "Optional 0.0-1.0 (unchanged if omitted)"}
                },
                "required": []
            }
        ),
        Tool(
            name="set_face_colors",
            description='Appearance / colour / paint faces of the active part by rules, one call for the whole model: [{rgb, component | body | feature, surface_kind, bbox, normal_dir, inside_outline, transparency, label}]. component covers the faces made by that program component and by the components it consumed; later rules win; mirrored bodies copy the colour of the mirror-image face (propagate_mirror). keep=true keeps the rules in the part: execute_python that changes the tree, delete_features, shape edits and apply_colour_rules colour new faces again (a label replaces its kept rule); each time they paint every face of the part, a minute or more with dozens of rules on a large part. Every write is read back; the answer counts faces per colour and body; mirror and pattern instances take the colours of their seed at every rebuild (instance_colours; keep_instance_colours=true keeps the written ones). Does not save: save_document keeps the colours and rules. In a shape program, model.appearance does the same after every build.',
            inputSchema={
                "type": "object",
                "properties": {
                    "rules": {"type": "array", "minItems": 1, "maxItems": 256,
                              "items": {"type": "object", "additionalProperties": False, "required": ["rgb"],
                                        "properties": {
                                            "rgb": {"description": "[r,g,b] 0-255 or \"#rrggbb\""},
                                            "component": {"type": "string"}, "body": {"type": "string"},
                                            "feature": {"type": "string"},
                                            "surface_kind": {"type": "string", "enum": ["plane", "cylinder", "cone", "sphere", "torus", "bspline", "other"]},
                                            "bbox": {"type": "array", "items": {"type": "array", "items": {"type": "number"}},
                                                     "description": "[[min x,y,z],[max x,y,z]] mm: face centre inside"},
                                            "normal_dir": {"type": "array", "items": {"type": "number"},
                                                           "description": "[x,y,z]: faces whose outward normal lies within normal_tolerance_deg (30) of it over normal_min_share (0.5) of their area"},
                                            "normal_tolerance_deg": {"type": "number", "exclusiveMinimum": 0, "maximum": 180},
                                            "normal_min_share": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
                                            "inside_outline": {"type": "object", "additionalProperties": False,
                                                               "required": ["plane", "polygon"],
                                                               "description": "Faces seen through a closed outline: plane {origin, normal} or {axis, offset_mm}, polygon [[x,y,z], ...] model mm, direction from the outline to the faces (default the plane normal, else its opposite); a face is in when its interior point lies inside the outline along direction and it is the first surface met there",
                                                               "properties": {"plane": {"type": "object"},
                                                                              "polygon": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                                                                              "direction": {"type": "array", "items": {"type": "number"}}}},
                                            "transparency": {"type": "number", "minimum": 0, "maximum": 1},
                                            "label": {"type": "string"}}}},
                    "propagate_mirror": {"type": "boolean", "default": True},
                    "keep_instance_colours": {"type": "boolean", "default": False,
                                              "description": "Switch PropagateVisualProperty off on the mirrors and patterns whose instances the rules colour, so the colours stay after a rebuild"},
                    "keep": {"type": "boolean", "default": False,
                             "description": "Keep the rules in the part and colour new faces again after later changes"},
                    "document_path": {"type": "string", "description": "Saved part to colour; default the active document"}
                },
                "required": ["rules"]
            }
        ),
        Tool(
            name="body_volume",
            description='Read native volume, surface area and centre of mass for one body, or all bodies if name is omitted.',
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Body name (all bodies if omitted)"},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="check_clearance",
            description='Measure two named bodies in user units; containment counts as overlap. min_clearance fails the check on insufficient gap or overlap. Use inspect_model(body_pairs) for batched revision-bound queries with lower/upper bounds.',
            inputSchema={
                "type": "object",
                "properties": {
                    "body_a": {"type": "string"},
                    "body_b": {"type": "string"},
                    "min_clearance": {"type": "number",
                                      "description": "Required clearance in user units; below it -> success=false"},
                    "unit": {"type": "string"}
                },
                "required": ["body_a", "body_b"]
            }
        ),

        # -------------------- Ray probing --------------------
        Tool(
            name="probe_ray",
            description='Return the first hit point and entity/body along a ray. Hits visible bodies only; hide occluders when needed. Coordinates and tolerance use user units.',
            inputSchema={
                "type": "object",
                "properties": {
                    "origin": {"type": "array", "items": {"type": "number"},
                               "description": "[x,y,z] ray origin"},
                    "direction": {"type": "array", "items": {"type": "number"},
                                  "description": "[dx,dy,dz] ray direction"},
                    "sel_type": {"type": "string", "enum": ["face", "edge", "vertex", "body"],
                                 "default": "face"},
                    "radius": {"type": "number", "default": 0.01,
                               "description": "Ray radius / tolerance (user units)"},
                    "unit": {"type": "string"}
                },
                "required": ["origin", "direction"]
            }
        ),
        Tool(
            name="probe_rays",
            description='Batch first-hit ray queries on visible bodies. Use for a specific location or section question; coordinates use user units. Faces and bodies go through one native RayIntersections call per 1000 rays (visible solid bodies) and each hit carries normal and a stable face_id; edges and vertices are probed ray by ray. For thousands of rays or a relief grid use ray_cast and height_map in execute_python.',
            inputSchema={
                "type": "object",
                "properties": {
                    "rays": {"type": "array",
                             "description": "List of {'origin':[x,y,z],'direction':[dx,dy,dz]}",
                             "items": {"type": "object"}},
                    "sel_type": {"type": "string", "enum": ["face", "edge", "vertex", "body"],
                                 "default": "face"},
                    "radius": {"type": "number", "default": 0.01},
                    "unit": {"type": "string"}
                },
                "required": ["rays"]
            }
        ),
        Tool(
            name="select_face_by_ray",
            description="Select a face by ray with a given Mark, for reference "
                        "end/start-conditions (more reliable than SelectByID2 at "
                        "rounded coordinates). Coords in user units; hits only "
                        "VISIBLE bodies.",
            inputSchema={
                "type": "object",
                "properties": {
                    "origin": {"type": "array", "items": {"type": "number"}},
                    "direction": {"type": "array", "items": {"type": "number"}},
                    "mark": {"type": "integer", "default": 0},
                    "append": {"type": "boolean", "default": False},
                    "radius": {"type": "number", "default": 0.01},
                    "unit": {"type": "string"}
                },
                "required": ["origin", "direction"]
            }
        ),
        Tool(
            name="probe_section",
            description='Sample visible bodies with a radial ray fan in axis=value (x/y/z). Returns the first hit per ray; theta=0 is +X for z, +Y for x, +Z for y. For body-scoped shape sections use inspect_model.',
            inputSchema={
                "type": "object",
                "properties": {
                    "axis": {"type": "string", "enum": ["x", "y", "z"],
                             "default": "z", "description": "Section plane normal"},
                    "value": {"type": "number", "default": 0,
                              "description": "Plane coordinate along axis (user units)"},
                    "origin": {"type": "array", "items": {"type": "number"},
                               "description": "Fan centre [x,y,z] (axis component overridden by value). Default [0,0,0]"},
                    "n_rays": {"type": "integer", "default": 36},
                    "angle_start": {"type": "number", "default": 0},
                    "angle_end": {"type": "number", "default": 360},
                    "sel_type": {"type": "string", "enum": ["face", "edge", "vertex", "body"],
                                 "default": "face"},
                    "radius": {"type": "number", "default": 0.01},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),

        # -------------------- View / Screenshot --------------------
        Tool(
            name="take_screenshot",
            description='Capture the active document with optional orientation and body/bbox framing. full_window includes the UI; zoom_to_fit=false preserves framing. frame_unreadable=true is failed visual evidence. For revision-bound multiview capture use observe_model.',
            inputSchema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Output image path (.jpg/.png)"},
                    "orientation": {"type": "string",
                                    "description": "isometric, front, back, left, right, top, bottom, trimetric, dimetric"},
                    "view_direction": {"type": "array", "items": {"type": "number"},
                                       "description": "Custom look direction [dx,dy,dz]"},
                    "up_direction": {"type": "array", "items": {"type": "number"}},
                    "zoom_to_fit": {"type": "boolean", "default": True,
                                    "description": "Fit part to window before capture (default on)"},
                    "zoom_to_bodies": {"type": "array", "items": {"type": "string"},
                                       "description": "Frame the view on these bodies (overrides zoom_to_fit)"},
                    "zoom_bbox": {"type": "object",
                                  "description": "Frame on {'min':[x,y,z],'max':[x,y,z]} in user units (overrides zoom_to_fit)"},
                    "width": {"type": "integer"},
                    "height": {"type": "integer"},
                    "compress": {"type": "boolean", "default": True},
                    "full_window": {"type": "boolean", "default": False,
                                    "description": "Capture the WHOLE SolidWorks window (ribbon, tree, status bar) for debugging, not just the model. Overlapping windows will appear."},
                    "unit": {"type": "string"}
                },
                "required": ["path"]
            }
        ),
        Tool(
            name="section_screenshot",
            description='Temporarily enable a section plane, frame and capture it, then disable the section and verify cleanup. Returns unreadable-frame diagnostics. Use for a specific internal-geometry question.',
            inputSchema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Output image path (.jpg/.png)"},
                    "plane": {"type": "string", "default": "Front",
                              "description": "Front | Top | Right or exact plane feature name"},
                    "offset": {"type": "number", "default": 0,
                               "description": "Section plane offset (user units)"},
                    "flip": {"type": "boolean", "default": False,
                             "description": "Flip which side is cut away"},
                    "orientation": {"type": "string",
                                    "description": "Optional named view before capture"},
                    "view_direction": {"type": "array", "items": {"type": "number"}},
                    "up_direction": {"type": "array", "items": {"type": "number"}},
                    "zoom_to_bodies": {"type": "array", "items": {"type": "string"}},
                    "zoom_bbox": {"type": "object"},
                    "zoom_to_fit": {"type": "boolean", "default": True},
                    "keep_section": {"type": "boolean", "default": False,
                                     "description": "Leave the section view ON after capture"},
                    "width": {"type": "integer"},
                    "height": {"type": "integer"},
                    "compress": {"type": "boolean", "default": True},
                    "unit": {"type": "string"}
                },
                "required": ["path"]
            }
        ),
        Tool(
            name="zoom_to",
            description='Center the live working view on named bodies, a feature or a bbox with margin. Use before focused expert/raw edits; observe_model restores this working view after its captures.',
            inputSchema={
                "type": "object",
                "properties": {
                    "bodies": {"type": "array", "items": {"type": "string"},
                               "description": "Body names to frame"},
                    "feature": {"type": "string", "description": "Feature name to frame"},
                    "bbox": {"type": "object",
                             "description": "{'min':[x,y,z],'max':[x,y,z]} in user units"},
                    "margin": {"type": "number", "default": 0.15,
                               "description": "Margin fraction of the largest span"},
                    "unit": {"type": "string"}
                },
                "required": []
            }
        ),
        Tool(
            name="normal_to_sketch",
            description='Orient an active 2D sketch face-on, preserve the nearest stable side/up, then verify axes and pixel framing. Automatic for supported sketch tools; no extra call needed after them.',
            inputSchema={
                "type": "object",
                "properties": {
                    "zoom_to_fit": {"type": "boolean", "default": True},
                    "angular_tolerance_deg": {
                        "type": "number", "default": 0.1,
                        "minimum": 0.001, "maximum": 5.0},
                    "prefer_native": {"type": "boolean", "default": True}
                },
                "required": []
            }
        ),
        Tool(
            name="set_view_orientation",
            description="Set the camera orientation (named view or custom "
                        "view_direction/up_direction) and optionally zoom to fit.",
            inputSchema={
                "type": "object",
                "properties": {
                    "orientation": {"type": "string", "default": "isometric"},
                    "view_direction": {"type": "array", "items": {"type": "number"}},
                    "up_direction": {"type": "array", "items": {"type": "number"}},
                    "zoom_to_fit": {"type": "boolean", "default": True}
                },
                "required": []
            }
        ),

        # -------------------- Sketch management --------------------
        Tool(
            name="close_sketch",
            description="Close/exit the active sketch.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
        Tool(
            name="get_sketch_status",
            description="Diagnostic: active sketch state, sketch count, sketch names.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),

        # -------------------- Freeze bar --------------------
        Tool(
            name="fix_freeze_bar",
            description='Disable the Freeze Bar and move it to the tree top. Automatic on connect and supported feature operations; use manually only to recover frozen features.',
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),

        # -------------------- Utility --------------------
        Tool(
            name="set_units",
            description="Set default unit for dimensions.",
            inputSchema={
                "type": "object",
                "properties": {
                    "unit": {"type": "string", "enum": ["mm", "inch", "m", "cm"]}
                },
                "required": ["unit"]
            }
        ),
        Tool(
            name="execute_python",
            description='Run Python on the shared STA with sw, doc, automation and typed COM helpers; print returns output. It runs on the document_path part (activated first) or the ACTIVE one; the answer names it. Raw API units are metres, the helpers work in mm: model_api_lookup("python") lists them, their failure answers and the COM traps; a failure carries details.call_hint and details.script_location. code, or script_path: a .py file run under its own name; args reaches it as ARGS; namespace="session" keeps global names for the next call on the same part; files given to register_helpers run first. progress(done, total, label) and the last printed lines show in RUNNING answers. checkpoint=true copies the part first. The answer holds the stdout (print summaries, not bulk data) and result as str(result) (json.dumps it); changes and feature_health when the tree changed, after a failure too while SolidWorks answers (post_state). A long run answers RUNNING: collect it with wait_operation; a timeout never cancels COM.',
            inputSchema={
                "type": "object",
                "properties": {"code": {"type": "string"},
                               "script_path": {"type": "string",
                                               "description": "Absolute path of a .py file to run instead of code"},
                               "args": {"type": "object", "additionalProperties": True,
                                        "description": "Values the script reads as the dictionary ARGS"},
                               "namespace": {"type": "string", "enum": ["fresh", "session"], "default": "fresh",
                                             "description": "session keeps the script's global names for the next "
                                                            "call while the same document is active"},
                               "command_in_progress": {"type": "boolean", "default": True,
                                                       "description": "Run the script inside ISldWorks."
                                                                      "CommandInProgress, as builds run: a COM call "
                                                                      "of a large part costs about 0.3 ms instead of "
                                                                      "4; false runs it outside, as before 6.44.0rc6"},
                               "checkpoint": PYTHON_CHECKPOINT,
                               "helpers": {"type": "array", "maxItems": 16, "items": {"type": "string"},
                                           "description": "Absolute .py files run before the script in this call "
                                                          "only, after the registered helpers"},
                               "document_path": {"type": "string",
                                                 "description": "Part to run the script on: activated (opened "
                                                                "silently when closed) and checked first. Default: "
                                                                "the active document"},
                               "colour_rules": {"type": "string", "enum": ["changed", "all", "defer"],
                                                "description": "Kept colour rules after a change: changed (default) "
                                                               "paints the bodies the script touched, all every face, "
                                                               "defer none until save_document"},
                               "post": {"type": "array", "uniqueItems": True,
                                        "items": {"type": "string",
                                                  "enum": ["changes", "health", "colour_rules", "revision"]},
                                        "description": "Checks after the script (default the first three; [] for a "
                                                       "reading script): changes, feature health, kept colour rules; "
                                                       "revision (asked for only) adds data.revision"}},
                "required": []
            }
        ),
        Tool(
            name="execute_python_async",
            description='Submit raw Python to the same serial STA and return job_id; wait_operation(operation_id=job_id) collects it. Does not enable parallel CAD or cancellation; raw API units are metres.',
            inputSchema={
                "type": "object",
                "properties": {"code": {"type": "string"}, "checkpoint": PYTHON_CHECKPOINT},
                "required": ["code"]
            }
        ),
        Tool(
            name="get_job_result",
            description='Compatibility alias of wait_operation: COM-free status/result of any operation by job_id (operation_id). timeout optionally waits in seconds (0 returns immediately); waiting never cancels the job.',
            inputSchema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "string"},
                    "timeout": {"type": "number", "default": 0,
                                "description": "Seconds to block waiting (0 = return immediately)"}
                },
                "required": ["job_id"]
            }
        ),
        Tool(
            name="list_jobs",
            description="List all async execution jobs and their statuses.",
            inputSchema={"type": "object", "properties": {}, "required": []}
        ),
    ]
    tools.extend([
        Tool(name="get_request_status", description="COM-free durable receipt lookup by idempotency_key (request_receipt.key of a mutation answer). Historical evidence only; never executes or retries CAD.",
             inputSchema={"type":"object", "properties":{"idempotency_key":{"type":"string","minLength":1,"maxLength":256}}, "required":["idempotency_key"], "additionalProperties":False}),
        Tool(name="wait_operation", description="Collect a long operation: COM-free bounded wait by operation_id. While it runs returns a short status RUNNING (elapsed_sec, stage, progress); once it finishes returns exactly the result of the original tool, including views. Never cancels, repeats or alters the operation. Sends MCP progress notifications while it waits.",
             inputSchema={"type":"object", "properties":{
                 "operation_id":{"type":"string", "minLength":1},
                 "wait_sec":{"type":"number", "minimum":0, "maximum":MAX_WAIT_SEC,
                             "description":f"Seconds this call waits: at most {SYNC_WAIT_SEC:g} for an unknown client, {client_wait.APP_MOST_SEC:g} (default {client_wait.APP_WAIT_SEC:g}) in the Claude desktop app, {MAX_WAIT_SEC:g} (default {LONG_WAIT_SEC:g}) in Claude Code (get_executor_status: client). Call again while RUNNING"}},
                 "required":["operation_id"], "additionalProperties":False}),
        Tool(name="get_session_report", description="COM-free counters of this MCP session from its local call trace: calls and seconds by tool, mutations and how many answered RUNNING, recovery calls, errors by code, answer and input sizes, slowest operations. Program text is never stored. Use it to review a modeling run.",
             inputSchema={"type":"object", "properties":{}, "additionalProperties":False}),
        Tool(name="get_executor_status", description="COM-free executor status, safe while SolidWorks is busy: busy=true is running work (use wait_operation), quarantined=true an unknown outcome. Reports server.version, code_changed_since_start (true: reconnect to load new code), the client and its wait limit, and SolidWorks memory. With operation_id adds its status and result_summary.",
             inputSchema={"type":"object", "properties":{"operation_id":{"type":"string"},
                 "verbose":{"type":"boolean", "default":False, "description":"Include the complete retained result of operation_id"}}, "additionalProperties":False}),
        Tool(name="reconcile_session", description="Only for an unknown outcome (quarantined session): inspect native state by the journal operation_id; not needed after a finished long operation. Never replays the command; an orphaned COM worker needs a verified SolidWorks restart.",
             inputSchema={"type":"object", "properties":{"operation_id":{"type":"string"}}, "required":["operation_id"], "additionalProperties":False}),
    ])
    result = augment_tool_schemas(tools + NEW_TOOLS)
    for tool in result:
        if tool.name not in {"model_api_lookup", "measure_reference", "get_executor_status", "get_request_status", "get_job_result", "list_jobs", "wait_operation", "get_session_report"}:
            tool.inputSchema.setdefault("properties", {})["execution_timeout_sec"] = {
                "type":"number", "exclusiveMinimum":0, "maximum":MAX_WAIT_SEC,
                "description":"How long this call waits, including queue time. The operation keeps running after that: the call returns status RUNNING and wait_operation collects the result."}
        if tool.name in IMAGE_TOOLS:
            tool.inputSchema.setdefault("properties", {})["return_images"] = dict(RETURN_IMAGES)
        if tool.name in MUTATING_TOOLS and tool.name not in {"observe_model", "export_model"} | DOCUMENT_TARGETLESS_TOOLS:
            props = tool.inputSchema.setdefault("properties", {})
            if tool.name not in UNKEYED_DOCUMENT_TOOLS:
                props.setdefault("idempotency_key", {"type":"string", "minLength":1, "maxLength":256,
                    "description":"Durable request identity; shape mutations derive it from document, starting revision and payload (with the text of code_path) when omitted. An identical request is answered from its receipt (request_receipt.replayed) instead of running twice. It runs again when nothing would be duplicated: a create that left no file, or the same edit after mode=revert. An identical edit that FAILED is not run again: pass a new key to repeat it."})
            if "document_path" not in props:
                # The server activates this document before the tool runs
                # (_activate_document_path); the argument always works, with or without idempotency_key.
                SERVER_TARGETED_TOOLS.add(tool.name)
                props["document_path"] = {"type":"string", "description":DOCUMENT_PATH_DESCRIPTION.get(tool.name, DOCUMENT_PATH_GENERIC)}
            if tool.name not in UNKEYED_DOCUMENT_TOOLS:
                props.setdefault("expected_revision", {"type":"string", "description":"Starting revision from get_model_context; required with idempotency_key or plan_id"})
        elif tool.name in SERVER_TARGETED_READS:
            # H-01: read-only document tools take document_path as well; the server activates it, then restores.
            SERVER_TARGETED_TOOLS.add(tool.name)
            tool.inputSchema.setdefault("properties", {}).setdefault(
                "document_path", {"type":"string", "description":DOCUMENT_PATH_DESCRIPTION.get(tool.name, DOCUMENT_PATH_GENERIC)})
    from .tool_lifecycle import annotate_lifecycle
    return sorted(annotate_lifecycle(result), key=lambda tool: tool.name not in SHAPE_TOOL_NAMES)


# get_job_result is a deprecated alias of wait_operation: still dispatched, listed in the expert catalog only.
CORE_SESSION_TOOLS = {'get_executor_status','get_request_status','reconcile_session','wait_operation'}


def _expert_tool():
    return Tool(name='expert_tools',description='Discover expert operations: list with optional query (a word or a category: sketch, geometry, reference, view, export, appearance, session, document, raw_api, measure, presentation, checkpoint, features), describe one schema (brief=true: argument names and types), then call with nested arguments. Covers colours (set_face_colors, set_body_color), export_file, open/close_document, restart_solidworks, get_session_report, a turntable of the model for screen recording (present_model), checkpoints of a part (create_checkpoint, restore_checkpoint), the feature tree (feature_health: errors and broken references; delete_features: the named features only, dependents listed first; suppress_features, set_sketch_plane, group_features, reorder_feature, rollback_to), custom features and raw API (execute_python, checkpoint=true for a way back). DEPRECATED entries name replacements. execution_timeout_sec and return_images of the called tool go inside arguments. Read model_api_lookup("python") before execute_python.',
        inputSchema={'type':'object','properties':{
            'action':{'type':'string','enum':['list','describe','call'],'default':'list'},
            'query':{'type':'string','description':'Case-insensitive literal substring of the tool name or description. Use one keyword or a tool name.'},'name':{'type':'string'},
            'brief':{'type':'boolean','description':'describe: argument names and types only'},
            'arguments':{'type':'object','additionalProperties':True},
            'lease_token':{'type':'string','description':'call: the token of session_lease while a lease holds'}},'additionalProperties':False})


@server.list_tools()
async def list_tools() -> list[Tool]:
    catalog = _all_tools()
    if os.environ.get('SOLIDWORKS_MCP_TOOL_PROFILE','shape').lower() == 'expert':
        tools = catalog + [_expert_tool()]
    else:
        tools = [tool for tool in catalog if tool.name in SHAPE_TOOL_NAMES | CORE_SESSION_TOOLS] + [_expert_tool()]
    # Clients with a strict function-schema subset get portable copies; calls are still validated
    # against the full schema (_full_tool).
    if schema_profile(_client_name()) == 'portable':
        tools = [portable_tool(tool) for tool in tools]
    return tools


def _full_tool(name):
    """The tool with its full schema, whatever copy the client was shown."""
    if name == 'expert_tools':
        return _expert_tool()
    return next((tool for tool in _all_tools() if tool.name == name), None)


def _image_mode(requested=None):
    """How the views of an answer travel (D7): the call's return_images, else SOLIDWORKS_MCP_RETURN_IMAGES, else
    thumbnails. The older switch SOLIDWORKS_MCP_INLINE_IMAGES still works: 0 is paths, 1 inline."""
    if requested in IMAGE_MODES:
        return requested
    chosen = os.environ.get('SOLIDWORKS_MCP_RETURN_IMAGES', '').strip().lower()
    if chosen in IMAGE_MODES:
        return chosen
    legacy = os.environ.get('SOLIDWORKS_MCP_INLINE_IMAGES')
    if legacy is not None:
        return 'paths' if legacy == '0' else 'inline'
    return DEFAULT_IMAGE_MODE


def _inline_images():
    """Whether views travel inline at all (thumbnails or full size): not with SOLIDWORKS_MCP_INLINE_IMAGES=0 or
    return_images paths, for clients without image input."""
    return _image_mode() != 'paths'


EXPERT_CATEGORIES = {
    'export': {'export_file', 'export_bundle', 'save_document', 'render_sketch_svg', 'export_sketch_geometry',
               'export_print_set', 'pack_and_go'},
    'appearance': {'set_part_color', 'set_body_color', 'set_face_colors', 'set_body_transparency', 'show_body',
                   'hide_body',
                   'apply_colour_rules', 'list_colour_rules', 'clear_colour_rules'},
    'session': {'restart_solidworks', 'get_session_report', 'get_session_metrics', 'recover_environment',
                'get_environment_status', 'connect_solidworks', 'get_capabilities', 'list_jobs', 'get_job_result',
                'get_solidworks_info', 'set_units', 'server_memory', 'session_lease', 'cancel_operation'},
    'document': {'open_document', 'close_document', 'create_new_part', 'create_new_assembly', 'save_document',
                 'import_file',
                 'get_document_info', 'list_open_documents', 'list_external_references',
                 'break_external_references', 'split_part_to_assembly', 'rebuild_references', 'history'},
    'mechanism': {'drive_mate', 'route_hose'},
    'photo': {'solve_camera', 'overlay_model', 'photo_to_model', 'blueprint'},
    'mesh': {'mesh_geometry', 'bind_mesh'},
    'print': {'print_check', 'export_print_set', 'identify_print'},
    'raw_api': {'execute_python', 'execute_python_async', 'register_helpers', 'reset_namespace'},
    'measure': {'body_volume', 'check_clearance', 'probe_section', 'list_bodies', 'list_features', 'probe_ray',
                'probe_rays', 'compare_body_silhouette_to_image', 'compare_sketches', 'compare_sketch_to_reference',
                'compare_sketch_to_image'},
    'presentation': {'present_model'},
    'checkpoint': {'create_checkpoint', 'list_checkpoints', 'restore_checkpoint'},
    'features': {'feature_health', 'delete_features', 'delete_feature', 'list_features', 'rename_feature',
                 'get_feature_status', 'rename_body', 'suppress_features', 'set_sketch_plane', 'group_features',
                 'reorder_feature', 'rollback_to'},
    # 51 tools, all of the geometry among them, had no category.
    'sketch': {'create_sketch', 'create_sketch_on_face', 'draw_line', 'draw_circle', 'draw_rectangle', 'draw_arc',
               'draw_polygon', 'sketch_contour', 'close_sketch', 'get_sketch_status', 'normal_to_sketch',
               'create_parametric_sketch', 'add_dimensions_batch', 'analyze_sketch_dof', 'image_to_sketch'},
    'geometry': {'advanced_extrude', 'advanced_cut', 'fillet_edges', 'chamfer_edges', 'revolve_boss', 'shell',
                 'linear_pattern', 'circular_pattern', 'mirror_feature', 'create_revolved_body', 'create_swept_member',
                 'create_multibody_insert', 'select_face_by_ray', 'run_transaction', 'execute_cad_plan',
                 'sync_model_graph', 'extrude_sketch', 'cut_extrude', 'create_semantic_primitive'},
    'reference': {'reference_plane', 'reference_axis'},
    'view': {'take_screenshot', 'section_screenshot', 'zoom_to', 'set_view_orientation', 'fix_freeze_bar'},
}
# E3: what a query names that is no expert tool, and where it lives instead.
NOT_EXPERT = {
    'boolean': 'combine(op, bodies) in execute_python; model.combine in a shape program',
    'combine': 'combine(op, bodies) in execute_python; model.combine in a shape program',
    'union': 'combine("add", bodies) in execute_python; model.combine(operation="union")',
    'subtract': 'combine("subtract", bodies) in execute_python; model.combine(operation="difference")',
    'intersect': 'combine("intersect", bodies) in execute_python; model.combine(operation="intersection")',
    'loft': 'model.loft, model.sectioned_solid and model.loft_surface in a shape program',
    'knit': 'model.knit in a shape program', 'thicken': 'model.thicken in a shape program',
    'surface': 'model.boundary_surface, model.loft_surface, model.offset_surface, model.planar_surface, model.knit',
    'ray': 'ray_cast and height_map in execute_python; probe_model(mode="rays") is a main tool',
    'height': 'probe_model(mode="height_map") is a main tool; height_map in execute_python',
    'section': 'probe_model(mode="sections") and section_reference are main tools',
    'interference': 'inspect_model(body_pairs=...) is a main tool', 'clearance': 'inspect_model(body_pairs=...)',
    'revision': 'get_model_context is a main tool', 'view': 'observe_model is a main tool',
    'insert': 'IPartDoc.InsertPart3 in execute_python (model_api_lookup("python"), raw calls)',
    'mate': 'asm.mate.* in an assembly program; mate(kind, a, b) in execute_python (model_api_lookup("assembly"))',
    'port': 'model.port in a shape program; add_port in execute_python (model_api_lookup("assembly"))',
    'motion': 'asm.check.motion in an assembly program; motion(moving, axis, angles=) in execute_python '
              '(model_api_lookup("assembly"))',
    'context': 'with edit_component(c) as edit: in execute_python (model_api_lookup("assembly")); an assembly '
               'program builds parts by asm.part_from_program',
}
# Arguments every call takes that say nothing about the command (left out of describe(brief=true)).
SERVICE_ARGUMENTS = {'execution_timeout_sec', 'idempotency_key', 'recovery'}
# Words people search for that the tool names do not contain.
EXPERT_SYNONYMS = {'save': 'export', 'saveas': 'export', 'step': 'export', 'stl': 'export', '3mf': 'export',
                   'colour': 'appearance', 'color': 'appearance', 'paint': 'appearance', 'material': 'appearance',
                   'restart': 'session', 'memory': 'session', 'python': 'raw_api', 'com': 'raw_api',
                   'open': 'document', 'close': 'document', 'measure': 'measure', 'distance': 'measure',
                   'turntable': 'presentation', 'video': 'presentation', 'record': 'presentation',
                   'recording': 'presentation', 'spin': 'presentation', 'rotate': 'presentation',
                   'showcase': 'presentation', 'demo': 'presentation',
                   'undo': 'checkpoint', 'restore': 'checkpoint', 'backup': 'checkpoint',
                   'snapshot': 'checkpoint', 'rollback': 'checkpoint',
                   'delete': 'features', 'remove': 'features', 'health': 'features', 'errors': 'features',
                   'tree': 'features', 'whatswrong': 'features', "what's wrong": 'features',
                   'dependents': 'features', 'cascade': 'features', 'broken': 'features',
                   'cut': 'geometry', 'extrude': 'geometry', 'boss': 'geometry', 'fillet': 'geometry',
                   'chamfer': 'geometry', 'pattern': 'geometry', 'mirror': 'geometry', 'sweep': 'geometry',
                   'revolve': 'geometry', 'feature': 'geometry', 'line': 'sketch', 'arc': 'sketch',
                   'circle': 'sketch', 'dimension': 'sketch', 'plane': 'reference', 'axis': 'reference',
                   'camera': 'view', 'screenshot': 'view', 'zoom': 'view', 'orientation': 'view',
                   'ray': 'measure', 'volume': 'measure', 'probe': 'measure'}


def _expert_category(name):
    return next((category for category, names in EXPERT_CATEGORIES.items() if name in names), None)


def _unknown_expert_text(name, catalog):
    """Why a name is not an expert tool, with the nearest names."""
    import difflib
    if name in SHAPE_TOOL_NAMES | CORE_SESSION_TOOLS:
        return f"{name!r} is a main tool: call it directly, not through expert_tools"
    close = difflib.get_close_matches(str(name), sorted(catalog), n=3, cutoff=0.6)
    hint = f"; did you mean {', '.join(close)}?" if close else ''
    return (f"Unknown expert tool {name!r}{hint}. expert_tools(action=\"list\", query=...) searches the catalog; "
            "main tools (get_model_context, observe_model, wait_operation, ...) are called directly")


def _resolve_expert(arguments):
    import jsonschema
    jsonschema.validate(arguments,_expert_tool().inputSchema)
    catalog = {t.name:t for t in _all_tools() if t.name not in SHAPE_TOOL_NAMES | CORE_SESSION_TOOLS}
    action=arguments.get('action','list'); name=arguments.get('name')
    from .tool_lifecycle import catalog_summary
    if 'brief' in arguments and action!='describe':raise ValueError('brief is only supported by describe')
    if action=='list':
        if name is not None or 'arguments' in arguments:raise ValueError('list accepts only query')
        query=arguments.get('query','').lower().strip()
        category=EXPERT_SYNONYMS.get(query, query if query in EXPERT_CATEGORIES else None)
        from .tool_lifecycle import catalog_summary
        tools=[]
        for t in catalog.values():
            own=_expert_category(t.name)
            if (query in t.name.lower() or query in t.description.lower() or
                    (category is not None and own == category)):
                tools.append({**catalog_summary(t), **({'category': own} if own else {})})
        data={'tools':tools, 'categories':sorted(EXPERT_CATEGORIES)}
        elsewhere = NOT_EXPERT.get(query)
        if elsewhere:
            data['not_an_expert_tool'] = elsewhere
        if not tools:
            data['hint']='query matches a tool name, its description or a category: '+', '.join(sorted(EXPERT_CATEGORIES))
            if elsewhere:
                data['hint'] = elsewhere + '. ' + data['hint']
    else:
        if 'query' in arguments:raise ValueError('query is only supported by list')
        if name not in catalog:raise ValueError(_unknown_expert_text(name, catalog))
        if action=='describe':
            if 'arguments' in arguments:raise ValueError('describe does not execute arguments')
            data={'tool':catalog[name].model_dump(exclude_none=True)}
            if name=='execute_python':
                # F9: the names a script finds ready (helpers included), without reading their sources.
                data['namespace']=_namespace_names()
            if arguments.get('brief'):
                # E3: after a context compaction the names and types are what a client needs again.
                schema=catalog[name].inputSchema or {}
                data={'tool':{'name':name,'description':catalog_summary(catalog[name])['description'],
                              'arguments':{key:(spec.get('enum') or spec.get('type') or 'any')
                                           for key,spec in (schema.get('properties') or {}).items()
                                           if key not in SERVICE_ARGUMENTS},
                              'required':list(schema.get('required') or [])}}
        else:
            from .argument_check import check
            native_args=arguments.get('arguments',{})
            # Nested arguments: aliases renamed and unknown keys refused like top-level ones
            # (raises ArgumentError with unknown/allowed), then JSON text decoded.
            if isinstance(native_args,dict):
                native_args=check(name,catalog[name].inputSchema,native_args,where='arguments')
            native_args,_=_coerce_arguments(name,catalog[name].inputSchema,native_args)
            jsonschema.validate(native_args,catalog[name].inputSchema)
            return name,native_args
    return {'success':True,'message':'Expert tool catalog','error_code':0,'error_name':'swSuccess','data':data}


# ============================================================================
# Result Formatter
# ============================================================================

def format_result(r: Dict) -> str:
    """Format result dictionary as readable text"""
    status = "SUCCESS" if r["success"] else "ERROR"
    lines = [f"[{status}] {r['message']}"]

    if not r["success"]:
        name = r.get('error_name')
        if r.get('error_code') == -1 or (isinstance(name, str) and not name.startswith('sw')):
            # A domain code (SECTION_ORDER, STALE_REVISION) is the error itself.
            lines.append(f"Error Code: {name}")
        else:
            lines.append(f"Error Code: {r['error_code']} ({name})")

    if r.get("data"):
        data = r["data"]
        if isinstance(data, dict) and any(isinstance(data.get(key), str) and data[key].strip()
                                          for key in ('stdout', 'stderr', 'traceback')):
            # E2: output and traceback the message already prints are not repeated in the details.
            message = str(r.get('message') or '')
            data = {key: value for key, value in data.items()
                    if not (key in ('stdout', 'stderr', 'traceback') and isinstance(value, str) and value.strip()
                            and value.strip() in message)}
        # Compact separators: the reader is a model, and whitespace is context.
        lines.append("Details: " + json.dumps(data, separators=(",", ":"),
                                               ensure_ascii=False, default=str))

    return "\n".join(lines)


def _outcome_unknown(result: dict) -> bool:
    """True when a failed call reports that the native outcome is unknown.

    A successful answer may carry text under "details"; only a dictionary is the error form.
    """
    data = result.get("data") or {}
    details = (data.get("error") or {}).get("details") or data.get("details") or {}
    return isinstance(details, dict) and bool(details.get("native_outcome_unknown"))


def _is_com_free(name: str, arguments: dict) -> bool:
    """Shape tools answered without SolidWorks, so they stay responsive while the STA is busy."""
    if name == 'compare_reference':
        # The native silhouette reads the bodies of the open part.
        return (arguments or {}).get('source', 'draft') != 'native'
    if name == 'probe_reference':
        # Only a render with the model beside the reference reads native bodies.
        return not (arguments or {}).get('document_path')
    if name == 'probe_model':
        # The draft of the program is probed without SolidWorks; the built part needs native rays (H-23: rays with
        # source 'draft' and no code are native rays on document_path).
        arguments = arguments or {}
        return arguments.get('source', 'native') == 'draft' and not (
            arguments.get('mode') == 'rays' and arguments.get('code') is None and arguments.get('code_path') is None)
    if name == 'print_check':
        arguments = arguments or {}
        return arguments.get('source') == 'draft' or any(arguments.get(key) is not None for key in ('code', 'code_path', 'mesh_path'))
    if name == 'present_model':
        # stop only flags the running turn, which holds the STA until it sees the flag.
        return (arguments or {}).get('action') == 'stop'
    return (name in {'model_api_lookup', 'measure_reference', 'get_session_metrics', 'register_helpers',
                     'reset_namespace', 'server_memory', 'cancel_operation', 'history', 'route_hose', 'solve_camera',
                     'overlay_model', 'photo_to_model', 'blueprint', 'mesh_geometry', 'identify_print'} or
            # Only the release that closes documents needs SolidWorks.
            (name == 'session_lease' and not ((arguments or {}).get('action') == 'release' and
                                              (arguments or {}).get('close_opened'))) or
            (name == 'execute_model_code' and not _is_effectively_mutating(name, arguments)))


def _is_effectively_mutating(name: str, arguments: dict) -> bool:
    if name == "execute_model_code":
        # preview builds in a temporary part: it needs the CAD owner like a mutation, but saves nothing.
        return (arguments or {}).get("mode", "analyze") in {"create", "edit", "revert", "preview"}
    if name == "image_to_sketch":
        commit_mode = ((arguments or {}).get("commit") or {}).get(
            "mode", "commit_if_confident")
        if commit_mode in {"analyze_only", "preview"}:
            return False
    return name in MUTATING_TOOLS


def _offline_snapshot() -> Dict:
    return {
        "document": None,
        "path": None,
        "feature_count": 0,
        "solid_body_count": 0,
        "active_sketch": None,
    }


def _run_isolated_process(command, *, timeout, cwd, env=None,
                          cancel_event=None):
    """Run one child process with bounded timeout and cooperative cancellation."""
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        cwd=cwd, stdin=subprocess.DEVNULL, env=env)
    started = time.monotonic()
    cancelled = False
    timed_out = False
    try:
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                process.kill()
                break
            if time.monotonic() - started >= float(timeout):
                timed_out = True
                process.kill()
                break
            time.sleep(0.05)
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    return {
        "return_code": process.returncode,
        "stdout": stdout or "",
        "stderr": stderr or "",
        "cancelled": cancelled,
        "timed_out": timed_out,
        "elapsed_sec": time.monotonic() - started,
    }


def _dispatch_offline_worker(automation, name: str, arguments: dict,
                             cancel_event=None) -> Dict:
    if name not in {"image_to_sketch", "compare_sketch_to_reference",
                    "compare_body_silhouette_to_image", "compare_sketches"}:
        return automation._error(
            "CAPABILITY_UNAVAILABLE",
            f"Offline worker does not support '{name}'")
    budget = (arguments or {}).get("budget") or {}
    timeout = float(budget.get("max_elapsed_sec", 300))
    if timeout <= 0:
        return automation._error(
            "BUDGET_EXCEEDED", "Offline worker time budget is exhausted",
            details={"limit": "max_elapsed_sec", "allowed": timeout})
    with tempfile.TemporaryDirectory(
            prefix="solidworks-mcp-vector-worker-") as directory:
        request_path = str(Path(directory) / "request.json")
        response_path = str(Path(directory) / "response.json")
        progress_path = str(Path(directory) / "progress.jsonl")
        with open(request_path, "w", encoding="utf-8") as handle:
            json.dump({"name": name, "arguments": arguments or {}}, handle,
                      ensure_ascii=False)
        command = [sys.executable, "-B", "-u", "-m",
                   "solidworks_mcp.vector_worker",
                   request_path, response_path]
        worker_environment = os.environ.copy()
        worker_environment["SOLIDWORKS_MCP_WORKER_PROGRESS"] = progress_path

        def progress_tail():
            try:
                with open(progress_path, "r", encoding="utf-8") as handle:
                    return handle.read()[-4000:]
            except Exception:
                return ""
        completed = _run_isolated_process(
            command, timeout=timeout,
            cwd=str(Path(__file__).resolve().parent.parent),
            env=worker_environment, cancel_event=cancel_event)
        if completed["cancelled"]:
            return automation._error(
                "WORKER_CANCELLED", "Offline image worker was cancelled",
                details={"elapsed_sec": completed["elapsed_sec"],
                         "stdout_tail": completed["stdout"][-2000:],
                         "stderr_tail": completed["stderr"][-2000:],
                         "progress_tail": progress_tail()})
        if completed["timed_out"]:
            return automation._error(
                "BUDGET_EXCEEDED",
                f"Offline vector worker exceeded {timeout:g} seconds",
                details={"limit": "max_elapsed_sec", "allowed": timeout,
                         "stdout_tail": completed["stdout"][-2000:],
                         "stderr_tail": completed["stderr"][-2000:],
                         "progress_tail": progress_tail()})
        if (completed["return_code"] != 0 or
                not os.path.isfile(response_path)):
            return automation._error(
                "IMAGE_LOW_CONFIDENCE", "Offline image worker failed",
                details={"return_code": completed["return_code"],
                         "stdout_tail": completed["stdout"][-2000:],
                         "stderr_tail": completed["stderr"][-2000:],
                         "progress_tail": progress_tail()})
        with open(response_path, "r", encoding="utf-8") as handle:
            result = json.load(handle)
        if not isinstance(result, dict) or "success" not in result:
            return automation._error(
                "IMAGE_LOW_CONFIDENCE",
                "Offline vector worker returned an invalid response")
        return result


def _dispatch_two_phase_sketch_comparison(automation,
                                          arguments: dict) -> Dict:
    """
    Export native sketch geometry in the COM process, then perform all image,
    NumPy/OpenCV/SciPy work in a killable subprocess with no SOLIDWORKS COM.
    """
    started = time.monotonic()
    original = copy.deepcopy(arguments or {})
    if "image_path" in original and "reference_image" not in original:
        original["reference_image"] = original.pop("image_path")
    sketch_name = str(original.get("sketch_name") or "")
    if not sketch_name:
        return automation._error(
            "INVALID_PLAN", "sketch_name is required")

    budget = dict(original.get("budget") or {})
    total_timeout = float(budget.get("max_elapsed_sec", 300))
    if total_timeout <= 0:
        return automation._error(
            "BUDGET_EXCEEDED", "Sketch comparison time budget is exhausted",
            details={"limit": "max_elapsed_sec", "allowed": total_timeout})

    logger.info(
        "Sketch comparison sketch=%s stage=com_geometry_export begin",
        sketch_name)
    export_result, geometry = automation._load_geometry_payload(
        sketch_name, "mm", include={
            "construction": True,
            "relations": False,
            "dimensions": False,
            "equations": False,
            "topology": True,
            "constraint_status": False,
        })
    if geometry is None:
        logger.info(
            "Sketch comparison sketch=%s stage=com_geometry_export failed",
            sketch_name)
        return export_result
    elapsed = time.monotonic() - started
    logger.info(
        "Sketch comparison sketch=%s stage=com_geometry_export complete "
        "entities=%s elapsed_sec=%.3f",
        sketch_name, len(geometry.get("entities") or []), elapsed)
    if elapsed >= total_timeout:
        return automation._error(
            "BUDGET_EXCEEDED",
            "Sketch geometry export exhausted the comparison budget",
            details={"limit": "max_elapsed_sec", "allowed": total_timeout,
                     "elapsed_sec": elapsed})

    worker_arguments = copy.deepcopy(original)
    worker_arguments["geometry_payload"] = geometry
    worker_arguments["budget"] = {
        **budget, "max_elapsed_sec": max(0.1, total_timeout - elapsed)}
    logger.info(
        "Sketch comparison sketch=%s stage=isolated_image_worker begin",
        sketch_name)
    result = _dispatch_offline_worker(
        automation, "compare_sketch_to_reference", worker_arguments)
    total_elapsed = time.monotonic() - started
    logger.info(
        "Sketch comparison sketch=%s stage=isolated_image_worker complete "
        "success=%s elapsed_sec=%.3f",
        sketch_name, bool(result.get("success")), total_elapsed)
    data = result.setdefault("data", {})
    data["execution_boundary"] = {
        "com_process": "native_geometry_export_only",
        "isolated_worker": "image_segmentation_rasterization_metrics",
        "native_image_libraries_in_com": False,
    }
    data["geometry_export"] = {
        "entity_count": len(geometry.get("entities") or []),
        "contour_count": len(geometry.get("contours") or []),
        "constraint_status_evaluation_skipped": True,
    }
    data["two_phase_elapsed_sec"] = round(total_elapsed, 3)
    for path in (original.get("outputs") or {}).values():
        if isinstance(path, str) and os.path.isfile(path):
            automation._runtime.increment("verification_artifacts")
    return result


def _read_json_if_available(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def _dispatch_native_body_capture_comparison(
        automation, original, applied_mesh_settings, total_timeout, started,
        cancel_event=None):
    """Run all potentially blocking body capture COM in a killable process."""
    screenshot_path = str(original["screenshot_path"])
    diagnostic_path = screenshot_path + ".body-comparison-diagnostic.json"
    with tempfile.TemporaryDirectory(
            prefix="solidworks-mcp-body-capture-") as directory:
        request_path = str(Path(directory) / "request.json")
        response_path = str(Path(directory) / "response.json")
        request = {
            "arguments": original,
            "mesh_directory": directory,
            "mesh_settings": applied_mesh_settings,
            "diagnostic_path": diagnostic_path,
        }
        with open(request_path, "w", encoding="utf-8") as handle:
            json.dump(request, handle, ensure_ascii=False)
        command = [sys.executable, "-B", "-u", "-m",
                   "solidworks_mcp.body_capture_worker",
                   request_path, response_path]
        remaining = max(0.1, total_timeout - (time.monotonic() - started))
        logger.info("Body comparison stage=isolated_native_capture begin")
        completed = _run_isolated_process(
            command, timeout=remaining,
            cwd=str(Path(__file__).resolve().parent.parent),
            env=os.environ.copy(), cancel_event=cancel_event)
        diagnostic = _read_json_if_available(diagnostic_path) or {}
        if completed["cancelled"] or completed["timed_out"]:
            code = ("WORKER_CANCELLED" if completed["cancelled"]
                    else "BUDGET_EXCEEDED")
            message = ("Native body capture worker was cancelled" if
                       completed["cancelled"] else
                       f"Native body capture exceeded {remaining:g} seconds")
            return automation._error(
                code, message, debug_artifacts=[diagnostic_path],
                details={
                    "limit": "max_elapsed_sec",
                    "allowed": total_timeout,
                    "elapsed_sec": time.monotonic() - started,
                    "native_capture": diagnostic,
                    "native_outcome_unknown": True,
                    "stdout_tail": completed["stdout"][-2000:],
                    "stderr_tail": completed["stderr"][-2000:],
                })
        capture = _read_json_if_available(response_path)
        if not isinstance(capture, dict):
            return automation._error(
                "INVARIANT_FAILED", "Native body capture worker failed",
                debug_artifacts=[diagnostic_path],
                details={
                    "return_code": completed["return_code"],
                    "native_capture": diagnostic,
                    "native_outcome_unknown": True,
                    "stdout_tail": completed["stdout"][-2000:],
                    "stderr_tail": completed["stderr"][-2000:],
                })
        if not capture.get("success"):
            capture.setdefault("data", {}).setdefault(
                "debug_artifacts", []).append(diagnostic_path)
            capture["data"]["native_capture"] = diagnostic
            return capture
        capture_data = capture.get("data") or {}
        elapsed = time.monotonic() - started
        if elapsed >= total_timeout:
            return automation._error(
                "BUDGET_EXCEEDED",
                "Native body capture exhausted the comparison budget",
                debug_artifacts=[diagnostic_path],
                details={"limit": "max_elapsed_sec", "allowed": total_timeout,
                         "elapsed_sec": elapsed,
                         "native_capture": diagnostic})
        worker_arguments = copy.deepcopy(original)
        worker_arguments.update({
            "candidate_source": "native_mesh",
            "capture_screenshot": False,
            "screenshot_data": capture_data["screenshot_data"],
            "mesh_paths": capture_data["mesh_paths"],
            "mesh_settings": capture_data["mesh_settings"],
            "bodies": capture_data["body_names"],
            "budget": {
                **dict(original.get("budget") or {}),
                "max_elapsed_sec": max(0.1, total_timeout - elapsed),
            },
        })
        logger.info("Body comparison stage=isolated_mesh_worker begin")
        result = _dispatch_offline_worker(
            automation, "compare_body_silhouette_to_image",
            worker_arguments, cancel_event=cancel_event)
        data = result.setdefault("data", {})
        data["execution_boundary"] = {
            "com_process": "none",
            "isolated_native_capture_worker": (
                "orthographic_screenshot_and_native_stl_export"),
            "isolated_projection_worker": (
                "native_triangle_projection_union_and_reference_metrics"),
            "native_image_libraries_in_com": False,
        }
        data["native_capture"] = {
            "diagnostic_path": diagnostic_path,
            "last_completed_stage": diagnostic.get("last_completed_stage"),
            "triangle_count": diagnostic.get("triangle_count", 0),
            "body_triangles": diagnostic.get("body_triangles", {}),
            "visibility_restored": diagnostic.get("visibility_restored"),
        }
        data["two_phase_elapsed_sec"] = round(
            time.monotonic() - started, 3)
        return result


def _dispatch_two_phase_body_comparison(automation,
                                        arguments: dict,
                                        cancel_event=None) -> Dict:
    """Capture UI evidence and export native body meshes before comparison."""
    started = time.monotonic()
    original = copy.deepcopy(arguments or {})
    reference_image = str(original.get("reference_image") or "")
    screenshot_path = str(original.get("screenshot_path") or "")
    if not reference_image or not screenshot_path:
        return automation._error(
            "INVALID_PLAN", "reference_image and screenshot_path are required")

    budget = dict(original.get("budget") or {})
    total_timeout = float(budget.get("max_elapsed_sec", 300))
    if total_timeout <= 0:
        return automation._error(
            "BUDGET_EXCEEDED", "Body comparison time budget is exhausted",
            details={"limit": "max_elapsed_sec", "allowed": total_timeout})

    candidate_source = str(
        original.get("candidate_source") or "native_mesh").lower()
    if candidate_source not in {"native_mesh", "screenshot_segmentation"}:
        return automation._error(
            "INVALID_PLAN",
            "candidate_source must be native_mesh or screenshot_segmentation")

    mesh_options = None
    applied_mesh_settings = None
    if candidate_source == "native_mesh":
        mesh_options = {
            "quality": "fine", "binary": True, "preserve_origin": True,
            **dict(original.get("mesh") or {}),
        }
        try:
            applied_mesh_settings = automation._resolve_stl_settings(
                mesh_options, "mm")
        except (TypeError, ValueError) as exc:
            return automation._error("INVALID_PLAN", str(exc))
        if not bool(applied_mesh_settings.get("preserve_origin", True)):
            return automation._error(
                "INVALID_PLAN",
                "Native silhouette mesh must preserve the CAD origin")
        return _dispatch_native_body_capture_comparison(
            automation, original, applied_mesh_settings, total_timeout,
            started, cancel_event=cancel_event)

    orientation = str(original.get("orientation") or "front")
    requested_bodies = [str(name) for name in (original.get("bodies") or [])]
    mesh_directory = None
    mesh_context = None
    visibility_before = {}
    visibility_restored = True
    selected_names = list(requested_bodies)
    body_objects = {}
    doc = None
    if candidate_source == "native_mesh":
        doc, doc_error = automation.get_active_doc()
        if doc_error:
            return doc_error
        body_objects = {
            str(com_get(body, "Name", default="?")): body
            for body in (doc.GetBodies2(0, False) or [])}
        if not selected_names:
            selected_names = sorted(body_objects)
        missing = [name for name in selected_names if name not in body_objects]
        if missing:
            return automation._error(
                "INVARIANT_FAILED",
                f"Bodies not found for silhouette comparison: {missing}",
                details={"existing_bodies": sorted(body_objects)})
        if not selected_names:
            return automation._error(
                "INVARIANT_FAILED", "Document has no solid bodies")
        visibility_before = {
            name: bool(com_get(body, "Visible", default=True))
            for name, body in body_objects.items()}

    logger.info("Body comparison stage=com_screenshot begin")
    try:
        if candidate_source == "native_mesh":
            selected_set = set(selected_names)
            for name, body in body_objects.items():
                body.HideBody(name not in selected_set)
            try:
                doc.GraphicsRedraw2()
            except Exception:
                pass
        shot = automation.take_screenshot(
            screenshot_path, orientation=orientation,
            zoom_to_bodies=(selected_names if candidate_source == "native_mesh"
                            else requested_bodies or None),
            zoom_to_fit=not bool(selected_names or requested_bodies),
            compress=False)
    except Exception as exc:
        shot = automation._error(
            "IMAGE_LOW_CONFIDENCE",
            f"Body silhouette screenshot failed: {exc}")
    finally:
        if candidate_source == "native_mesh":
            restore_errors = []
            for name, body in body_objects.items():
                try:
                    body.HideBody(not visibility_before[name])
                except Exception as exc:
                    restore_errors.append(f"{name}: {exc}")
            visibility_restored = not restore_errors
            if restore_errors:
                logger.error(
                    "Body comparison visibility restore failed: %s",
                    restore_errors)
            try:
                doc.GraphicsRedraw2()
            except Exception:
                pass
    shot_data = shot.get("data") or {}
    shot_data["visibility_isolation"] = {
        "selected_bodies": selected_names,
        "previous_visibility": visibility_before,
        "restored": visibility_restored,
    }
    if (not shot.get("success") or shot_data.get("frame_unreadable") or
            not visibility_restored):
        logger.info("Body comparison stage=com_screenshot failed")
        return automation._error(
            "IMAGE_LOW_CONFIDENCE",
            "Body silhouette screenshot is unreadable or visibility was not restored",
            details={"screenshot": shot,
                     "visibility_restored": visibility_restored})
    elapsed = time.monotonic() - started
    logger.info(
        "Body comparison stage=com_screenshot complete elapsed_sec=%.3f",
        elapsed)
    if elapsed >= total_timeout:
        return automation._error(
            "BUDGET_EXCEEDED",
            "Body screenshot exhausted the comparison budget",
            details={"limit": "max_elapsed_sec", "allowed": total_timeout,
                     "elapsed_sec": elapsed})

    worker_arguments = copy.deepcopy(original)
    worker_arguments["candidate_source"] = candidate_source
    worker_arguments["capture_screenshot"] = False
    worker_arguments["screenshot_data"] = shot_data
    if candidate_source == "native_mesh":
        mesh_context = tempfile.TemporaryDirectory(
            prefix="solidworks-mcp-body-silhouette-")
        mesh_directory = mesh_context.__enter__()
        try:
            mesh_paths = []
            logger.info("Body comparison stage=com_native_mesh_export begin")
            try:
                for index, body_name in enumerate(selected_names):
                    mesh_path = os.path.join(
                        mesh_directory, f"body-{index:03d}.stl")
                    automation._export_body_stl(
                        doc, body_objects[body_name], mesh_path,
                        applied_mesh_settings)
                    automation._inspect_stl(mesh_path)
                    mesh_paths.append(mesh_path)
            except Exception as exc:
                logger.exception("Native body tessellation export failed")
                return automation._error(
                    "INVARIANT_FAILED",
                    f"Native body tessellation export failed: {exc}",
                    details={
                        "stage": "com_native_mesh_export",
                        "backend": (applied_mesh_settings or {}).get("backend"),
                        "body_names": selected_names,
                    })
            elapsed = time.monotonic() - started
            logger.info(
                "Body comparison stage=com_native_mesh_export complete "
                "bodies=%s elapsed_sec=%.3f", len(mesh_paths), elapsed)
            if elapsed >= total_timeout:
                return automation._error(
                    "BUDGET_EXCEEDED",
                    "Native mesh export exhausted the comparison budget",
                    details={"limit": "max_elapsed_sec",
                             "allowed": total_timeout,
                             "elapsed_sec": elapsed})
            worker_arguments["mesh_paths"] = mesh_paths
            worker_arguments["mesh_settings"] = {
                **applied_mesh_settings,
                "body_names": selected_names,
                "unit": "mm",
            }
            worker_arguments["bodies"] = selected_names
            worker_arguments["budget"] = {
                **budget, "max_elapsed_sec": max(0.1, total_timeout - elapsed)}
            logger.info("Body comparison stage=isolated_mesh_worker begin")
            result = _dispatch_offline_worker(
                automation, "compare_body_silhouette_to_image",
                worker_arguments)
        finally:
            mesh_context.__exit__(None, None, None)
    else:
        worker_arguments["budget"] = {
            **budget, "max_elapsed_sec": max(0.1, total_timeout - elapsed)}
        logger.info("Body comparison stage=isolated_image_worker begin")
        result = _dispatch_offline_worker(
            automation, "compare_body_silhouette_to_image", worker_arguments,
            cancel_event=cancel_event)
    total_elapsed = time.monotonic() - started
    logger.info(
        "Body comparison stage=isolated_worker complete success=%s "
        "elapsed_sec=%.3f", bool(result.get("success")), total_elapsed)
    data = result.setdefault("data", {})
    data["execution_boundary"] = {
        "com_process": (
            "orthographic_screenshot_and_native_stl_export" if
            candidate_source == "native_mesh" else
            "orthographic_screenshot_only"),
        "isolated_worker": (
            "native_triangle_projection_union_and_reference_metrics" if
            candidate_source == "native_mesh" else
            "image_segmentation_alignment_metrics"),
        "native_image_libraries_in_com": False,
    }
    data["two_phase_elapsed_sec"] = round(total_elapsed, 3)
    for path in (original.get("outputs") or {}).values():
        if isinstance(path, str) and os.path.isfile(path):
            automation._runtime.increment("verification_artifacts")
    return result


def _dispatch_two_phase_sketches_comparison(automation,
                                            arguments: dict) -> Dict:
    """Export both sketches through COM, then compare in an isolated worker."""
    started = time.monotonic()
    original = copy.deepcopy(arguments or {})
    reference_name = str(original.get("reference_sketch") or "")
    candidate_name = str(original.get("candidate_sketch") or "")
    if not reference_name or not candidate_name:
        return automation._error(
            "INVALID_PLAN", "reference_sketch and candidate_sketch are required")
    unit = str(original.get("unit") or "mm")
    budget = dict(original.get("budget") or {})
    total_timeout = float(budget.get("max_elapsed_sec", 300))
    if total_timeout <= 0:
        return automation._error(
            "BUDGET_EXCEEDED", "Sketch comparison time budget is exhausted",
            details={"limit": "max_elapsed_sec", "allowed": total_timeout})
    include = {
        "construction": True, "relations": False, "dimensions": False,
        "equations": False, "topology": False,
        "constraint_status": False,
    }
    logger.info(
        "Direct sketch comparison stage=com_geometry_export begin "
        "reference=%s candidate=%s", reference_name, candidate_name)
    ref_result, reference = automation._load_geometry_payload(
        reference_name, unit, include=include)
    if reference is None:
        return ref_result
    if reference_name == candidate_name:
        candidate = copy.deepcopy(reference)
    else:
        cand_result, candidate = automation._load_geometry_payload(
            candidate_name, unit, include=include)
        if candidate is None:
            return cand_result
    elapsed = time.monotonic() - started
    if elapsed >= total_timeout:
        return automation._error(
            "BUDGET_EXCEEDED",
            "Sketch geometry export exhausted the comparison budget",
            details={"limit": "max_elapsed_sec", "allowed": total_timeout,
                     "elapsed_sec": elapsed})
    worker_arguments = copy.deepcopy(original)
    worker_arguments["reference_geometry"] = reference
    worker_arguments["candidate_geometry"] = candidate
    worker_arguments["budget"] = {
        **budget, "max_elapsed_sec": max(0.1, total_timeout - elapsed)}
    logger.info("Direct sketch comparison stage=isolated_geometry_worker begin")
    result = _dispatch_offline_worker(
        automation, "compare_sketches", worker_arguments)
    total_elapsed = time.monotonic() - started
    data = result.setdefault("data", {})
    data["execution_boundary"] = {
        "com_process": "native_geometry_export_only",
        "isolated_worker": "sampling_spatial_index_symmetric_metrics",
        "native_scientific_libraries_in_com": False,
    }
    data["geometry_export"] = {
        "reference_entity_count": len(reference.get("entities") or []),
        "candidate_entity_count": len(candidate.get("entities") or []),
        "same_sketch_export_reused": reference_name == candidate_name,
        "constraint_status_evaluation_skipped": True,
    }
    data["two_phase_elapsed_sec"] = round(total_elapsed, 3)
    if original.get("report_path") and os.path.isfile(original["report_path"]):
        automation._runtime.increment("verification_artifacts")
    logger.info(
        "Direct sketch comparison stage=isolated_geometry_worker complete "
        "success=%s elapsed_sec=%.3f", bool(result.get("success")),
        total_elapsed)
    return result


def _dispatch_two_phase_vector_commit(automation, arguments: dict) -> Dict:
    """Run deep analysis in a killable worker, then commit only vector JSON."""
    started = time.monotonic()
    original = copy.deepcopy(arguments or {})
    analysis_arguments = copy.deepcopy(original)
    original_commit = original.get("commit") or {}
    analysis_arguments["commit"] = {
        "mode": "analyze_only",
        "min_confidence": original_commit.get("min_confidence", 0.9),
        "rollback_on_failure": True,
    }
    analysis_arguments.pop("idempotency_key", None)
    debug = analysis_arguments.setdefault("debug", {})
    debug["save_vector_json"] = True
    debug["save_reference_raster"] = True
    budget = dict(original.get("budget") or {})
    total_timeout = float(budget.get("max_elapsed_sec", 300))
    analysis_timeout = min(
        total_timeout, float(budget.get("analysis_timeout_sec", total_timeout)))
    analysis_arguments["budget"] = {
        **budget, "max_elapsed_sec": analysis_timeout}
    analysis = _dispatch_offline_worker(
        automation, "image_to_sketch", analysis_arguments)
    if not analysis.get("success"):
        return analysis
    elapsed = time.monotonic() - started
    if elapsed >= total_timeout:
        return automation._error(
            "BUDGET_EXCEEDED",
            f"Offline vector analysis exhausted {total_timeout:g} seconds",
            details={"limit": "max_elapsed_sec", "allowed": total_timeout,
                     "elapsed_sec": elapsed, "analysis": analysis.get("data")})
    remaining_timeout = max(0.0, total_timeout - elapsed)
    result = automation.commit_vector_analysis(
        analysis_result=analysis,
        sketch_name=original.get("sketch_name", ""),
        plane=original.get("plane", "Front"),
        unit=original.get("unit", "mm"),
        commit=original_commit,
        validation=original.get("validation") or {},
        budget={**budget, "max_elapsed_sec": remaining_timeout},
        idempotency_key=original.get("idempotency_key"))
    result.setdefault("data", {})["two_phase_elapsed_sec"] = round(
        time.monotonic() - started, 3)
    return result


# ============================================================================
# Tool Handlers
# ============================================================================

INLINE_WARN_BYTES = 300 * 1024


def tool_result_content(name, result, images=None):
    """Deliver view pixels inline (thumbnails by default, full size or not at all on request, D7); keep the legacy
    text block first."""
    result = copy.deepcopy(result)
    content = []
    data = result.get("data") or {}
    image_items = {item.get('path'): item for item in data.get('images', [])}
    paths = [item.get("path") for item in data.get("images", [])]
    if name in {"take_screenshot", "section_screenshot"} and result.get("success"):
        if not data.get("frame_unreadable"):
            paths.append(data.get("path"))
    mode = _image_mode(images)
    if mode == 'paths':
        # Clients without image input read the files named in the text (images[].path).
        paths = []
    paths = list(dict.fromkeys(p for p in paths if p))
    if paths and mode == 'thumbnails' and isinstance(result.get('data'), dict):
        result['data']['image_delivery'] = (f'thumbnails of at most {THUMBNAIL_PX} px; return_images="inline" for '
                                            'full size, or open images[].path')
    limit = THUMBNAIL_PX if mode == 'thumbnails' else INLINE_PX
    delivered_bytes = 0
    for path in paths:
        try:
            from PIL import Image
            import hashlib
            item = image_items.get(path)
            if item and item.get('sha256'):
                with open(path, 'rb') as artifact:
                    if hashlib.sha256(artifact.read()).hexdigest() != item['sha256']:
                        raise ValueError('Native observation image changed after capture')
            with Image.open(path) as source:
                img = source.convert("RGB")
            img.thumbnail((limit, limit), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            if item is not None and item.get('sha256'):
                item.update(delivered_size_px=list(img.size),
                            delivered_sha256=hashlib.sha256(buf.getvalue()).hexdigest())
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
            delivered_bytes += len(encoded)
            content.append(ImageContent(type="image", mimeType="image/png", data=encoded))
        except Exception as exc:
            if name == 'observe_model':
                result = {**result, 'success': False, 'message': str(exc),
                          'error_code': -1, 'error_name': 'OBSERVATION_IMAGE_DELIVERY_FAILED',
                          'data': {k: v for k, v in data.items() if k != 'images'}}
                content = []
                break
            content.append(TextContent(type="text", text=f"Image delivery failed: {exc}"))
    if delivered_bytes and isinstance(result.get('data'), dict):
        # E6: what the images cost the context; full-size inline pictures took 6.65 MB in nine car body calls.
        result['data']['image_bytes'] = delivered_bytes
        if mode == 'inline' and delivered_bytes > INLINE_WARN_BYTES:
            result['data']['image_warning'] = (f'{round(delivered_bytes / 1024)} KB of images in this answer: '
                                               'thumbnails (the default) or images[].path cost far less')
    content.insert(0, TextContent(type="text", text=format_result(result)))
    if name in SHAPE_TOOL_NAMES:
        return CallToolResult(content=content, structuredContent=result,
                              isError=not result.get("success", False))
    return content


def _executor_content(name, result, images=None):
    try:
        from .argument_check import notes as argument_notes
        renamed = argument_notes()
        if renamed and isinstance(result, dict) and isinstance(result.get('data') or {}, dict):
            # The call used aliases (path for filepath, tool for name): the answer names what they became.
            result = {**result, 'data': {**(result.get('data') or {}), 'normalized': renamed}}
        rendered = tool_result_content(name, result, images)
        if not isinstance(rendered, CallToolResult):
            rendered = CallToolResult(content=rendered, structuredContent=result,
                                      isError=not result.get('success', False))
        # Validate the same envelope as the SDK writer before it can close stdio.
        JSONRPCMessage(JSONRPCResponse(jsonrpc='2.0', id=0,
            result=rendered.model_dump(by_alias=True))).model_dump_json(by_alias=True, exclude_none=True)
        return rendered
    except Exception as exc:
        logger.warning('Tool response preparation failed for %s: %s', name, type(exc).__name__)
        original = result if isinstance(result, dict) else {}
        data = original.get('data')
        data = data if isinstance(data, dict) else {}
        error = data.get('error')
        error = error if isinstance(error, dict) else {}
        executor = data.get('executor')
        executor = executor if isinstance(executor, dict) else {}
        handler_success = original.get('success')
        handler_error = error.get('code')
        if type(handler_error) is not str:
            handler_error = original.get('error_name')
        safe_data = {'response_preparation': {
            'success': False, 'error_type': type(exc).__name__,
            'handler_success': handler_success if type(handler_success) is bool else None,
            'handler_error': handler_error if type(handler_error) is str and handler_success is False else None}}
        for operation_id in (executor.get('operation_id'), data.get('operation_id')):
            if type(operation_id) is str:
                safe_data['operation_id'] = operation_id
                break
        # Preserve only independently serializable outcome/receipt fields; never
        # modify the executor's result or replay a completed CAD operation.
        for key in ('status', 'request_receipt', 'timings_ms', 'native_outcome_unknown'):
            if key not in data:
                continue
            try:
                safe_data[key] = json.loads(json.dumps(data[key], allow_nan=False))
            except Exception:
                pass
        failed = failure('RESULT_SERIALIZATION_ERROR',
            'The tool handler returned, but its response could not be prepared for MCP. '
            'The operation was not repeated; inspect its status or request receipt before retrying.', **safe_data)
        return CallToolResult(content=[TextContent(type='text', text=format_result(failed))],
                              structuredContent=failed, isError=True)


def _reconcile_native(restarted):
    if restarted:
        # Drop proxies to the previous out-of-process server on the STA owner.
        sw_automation._sw_app = None
        sw_automation._connected = False
        sw_automation._shape_observation_cache = {}
    ui = detect_modal_dialog()
    if ui.get('modal'):
        return failure('MODAL_DIALOG_BLOCKING', 'Resolve the modal before reconciliation', ui=ui)
    result = dispatch_new_tool(sw_automation, 'get_model_context', {})
    if result.get('success'):
        result.setdefault('data', {})['reconciliation'] = {
            'state_inspected': True, 'original_operation_replayed': False,
            'solidworks_restart_verified': restarted,
            'acceptance': 'CURRENT_STATE_ONLY; inspect the model before further edits'}
    return result


def _client_info():
    """{'name', 'version'} of the MCP client of the current request; empty outside a request."""
    try:
        info = server.request_context.session.client_params.clientInfo
        return {'name': str(getattr(info, 'name', '') or ''), 'version': str(getattr(info, 'version', '') or '')}
    except Exception:
        return {}


def _client_name():
    """clientInfo.name of the MCP client of the current request, lower case; '' outside a request."""
    return (_client_info().get('name') or '').lower()


def _long_waits():
    """Whether the current client keeps a tool call open for minutes.

    Claude Code as the direct MCP client (claude-code) holds calls for hours and resets its
    30-minute idle timer on every progress notification. Long waits are for the clients in
    LONG_WAIT_CLIENTS, or for every client with SOLIDWORKS_MCP_LONG_WAIT=1;
    SOLIDWORKS_MCP_LONG_WAIT=0 turns them off. The Claude desktop app waits by its version
    (client_wait.app_waits): under two minutes, and 45 s in a version that cut calls at 60 s.
    """
    switch = os.environ.get('SOLIDWORKS_MCP_LONG_WAIT')
    if switch == '0':
        return False
    return switch == '1' or _client_name() in LONG_WAIT_CLIENTS


def _client_key():
    info = _client_info()
    return client_wait.client_key(info.get('name'), info.get('version'))


def _client_waits():
    """(seconds a call of the current client waits when it does not say, the most it may ask for)."""
    if _long_waits():
        waits = LONG_WAIT_SEC, MAX_WAIT_SEC
    elif client_wait.is_app(_client_name()) and os.environ.get('SOLIDWORKS_MCP_LONG_WAIT') != '0':
        waits = tuple(min(MAX_WAIT_SEC, value) for value in client_wait.app_waits(SYNC_WAIT_SEC))
    else:
        waits = SYNC_WAIT_SEC, SYNC_WAIT_SEC
    return client_wait.within(_client_key(), waits)


def _client_transport():
    """What the current client allows for one call and how to get longer waits."""
    name = _client_name()
    gave_up = client_wait.gave_up(_client_key())
    if gave_up:
        return {'call_limit_sec': gave_up['after_sec'], 'gave_up': gave_up,
                'note': ('this client gave up a call after %g s ("Request timed out"), so its calls wait at most %g s; '
                         'after a change of its limit delete %s' % (gave_up['after_sec'], _wait_limit(),
                                                                    client_wait.limits_file()))}
    if _long_waits():
        facts = LONG_WAIT_CLIENT_FACTS.get(name, {'call_limit': 'minutes', 'progress_extends_idle_timeout': True})
        return {**facts, 'note': 'long operations are collected in one call (default wait %g s)' % _default_wait()}
    if client_wait.is_app(name):
        version, holds = client_wait.app_version(), _wait_limit() > SYNC_WAIT_SEC
        return {'app_version': client_wait.version_text(version),
                **({'call_limit': 'minutes', 'progress_extends_idle_timeout': True} if holds else
                   {'call_limit_sec': 60, 'progress_extends_call': False}),
                # Measured 30.11.2026 (6.42.0rc2): probe_model(zone=...) arrived without zone, plane {origin, normal}
                # arrived with offset_mm 0, every call with tolerance_mm 0.1.
                'arguments': ('the bridge drops undeclared top-level arguments before they reach the server (no '
                              'INVALID_ARGUMENT: check names against the schema) and fills in declared defaults, '
                              'nested ones too'),
                'note': (('this version of the Claude desktop app holds a call for minutes: a call waits %g s, up to '
                          '%g s when it asks, and wait_operation collects a longer operation. '
                          % (_default_wait(), _wait_limit())
                          if holds else
                          'the MCP bridge of the Claude desktop app cut every call at 60 s before version 19.39161, so '
                          'a call waits at most %g s and wait_operation collects a longer operation. ' % _wait_limit())
                         + 'Registering this server in Claude Code itself (user scope in ~/.claude.json, or "claude '
                           'mcp add") makes the client claude-code, which waits for a whole build or export in one '
                           'call; remove the desktop-app entry to avoid two servers.')}
    return {'call_limit_sec': None, 'note': 'unknown client: calls wait at most %g s; set '
                                            'SOLIDWORKS_MCP_LONG_WAIT_CLIENTS after checking its timeout' % SYNC_WAIT_SEC}


def _wait_limit():
    """The longest wait this client may get: MAX_WAIT_SEC for long-wait clients, under three minutes in the Claude
    desktop app, else SYNC_WAIT_SEC."""
    return _client_waits()[1]


def _default_wait():
    """How long a call waits when it does not say: minutes for clients that keep calls open.

    Every RUNNING answer costs the caller a round trip and context; a client that holds a call
    open for minutes collects a long export in one call. The Claude desktop app waits under two
    minutes, an unknown client SOLIDWORKS_MCP_SYNC_WAIT_SEC, below the usual request limit.
    """
    return _client_waits()[0]


def _sync_wait(requested):
    """How long this call may block. It bounds the wait, never the operation.

    A longer wait than the client allows is shortened, never refused: the operation keeps
    running and wait_operation collects it.
    """
    if requested is None:
        return _default_wait()
    requested = float(requested)
    if not requested > 0:
        raise ValueError('execution_timeout_sec must be positive')
    return min(requested, _wait_limit())


# The last live answer of get_model_context per argument set; served while the STA is busy.
_LAST_CONTEXT = {}


def _context_key(arguments):
    return json.dumps({k: v for k, v in (arguments or {}).items() if k != 'execution_timeout_sec'},
                      sort_keys=True, default=str)


def _remember_context(arguments, result):
    data = result.get('data') if isinstance(result, dict) else None
    # Only a live context answer: not RUNNING, not an error, not itself from the cache.
    if (isinstance(data, dict) and result.get('success') and data.get('status') != 'RUNNING'
            and 'mcp_version' in data and not data.get('cache')):
        _LAST_CONTEXT[_context_key(arguments)] = {'result': copy.deepcopy(result), 'at': time.time()}
        while len(_LAST_CONTEXT) > 8:
            del _LAST_CONTEXT[next(iter(_LAST_CONTEXT))]


def _cached_context(arguments):
    """get_model_context from its last live answer while another CAD operation runs; None otherwise.

    COM-free: a long export or edit no longer turns a context read into a queue wait. The answer
    says it came from the cache, how old it is and which operation holds SolidWorks; a running
    mutation may change the revision it reports.
    """
    status = cad_executor.status()
    active = status.get('active')
    stored = _LAST_CONTEXT.get(_context_key(arguments))
    if not active or stored is None:
        return None
    op = cad_executor.find(active.get('operation_id'))
    if op is not None and op.response.done():
        # It has answered already and only leaves the STA: nobody waits, and the context may have changed with it.
        return None
    # Exports and observations write files or images, never the part itself.
    mutating = bool(op is not None and op.name not in {'export_model', 'observe_model'}
                    and _is_effectively_mutating(op.name, op.arguments))
    result = copy.deepcopy(stored['result'])
    result['message'] = 'Shape modeling context from cache: SolidWorks is busy with ' + str(active.get('tool'))
    result['data']['cache'] = {
        'from_cache': True, 'reason': 'CAD_BUSY', 'captured_at': stored['at'],
        'age_sec': round(time.time() - stored['at'], 1),
        'busy_operation': {key: active.get(key) for key in ('operation_id', 'tool', 'stage', 'elapsed_sec')},
        'revision_may_change': mutating,
        'note': ('a running mutation can change the document; read the context again after wait_operation'
                 if mutating else 'the running operation does not change the document')}
    return result


def _quarantine_facts():
    """Why the session is blocked and which journalled operation must be reconciled."""
    status = cad_executor.status()
    journal = status.get('journal') or {}
    facts = {'unresolved_operation_id': journal.get('operation_id'),
             'unresolved_status': journal.get('status'), 'unresolved_tool': journal.get('tool')}
    facts.update({key: status[key] for key in ('cause', 'owner_alive', 'recovery') if key in status})
    return facts


HEARTBEAT_SEC = 10.     # A progress notification at least this often keeps a waiting call alive.


async def _report_stages(session, token, op):
    """Optional progress notifications; correctness never depends on them.

    A new phase or counter is sent at once; a long native call that reports nothing still sends
    a heartbeat with the elapsed time, so a client that resets its timeout on progress waits on.
    """
    sent, last, last_sent = 0, None, 0.
    try:
        while True:
            state = cad_executor.operation_snapshot(op)
            progress = state.get('progress') or {}
            signature = (state['stage'], progress.get('completed'), progress.get('updated_at'))
            now = time.monotonic()
            if signature != last or now - last_sent >= HEARTBEAT_SEC:
                last, sent, last_sent = signature, sent + 1, now
                # MCP progress remains monotonic across phases; counters describe this phase only.
                await session.send_progress_notification(
                    token, sent, None, message=json.dumps({'stage': state['stage'], 'progress': progress,
                                                           'elapsed_sec': state.get('elapsed_sec')}))
            await asyncio.sleep(1)
    except Exception:
        return


def _start_reporter(op):
    try:
        context = server.request_context
        token = getattr(context.meta, 'progressToken', None) if context.meta else None
        if token is not None:
            return asyncio.create_task(_report_stages(context.session, token, op))
    except Exception:
        pass  # No request context, e.g. a direct in-process call.
    return None


def _with_wait_plan(result, wait_sec):
    """A RUNNING answer with an estimate says how many more waits it takes (a 30-minute
    operation cost 32 wait_operation calls) and that get_executor_status between them adds nothing."""
    try:
        data = result.get('data') if isinstance(result, dict) else None
        if not isinstance(data, dict) or data.get('status') != 'RUNNING':
            return result
        progress = data.get('progress') or {}
        eta = progress.get('eta_sec')
        done, total, elapsed = progress.get('completed'), progress.get('total'), data.get('elapsed_sec')
        if eta is None and all(isinstance(v, (int, float)) for v in (done, total, elapsed)) and 0 < done < total:
            # A script that reports progress(done, total) has no build history to estimate from: its own rate does
            # (6.45.0rc8 through MCP: 8 of 10 steps after 45 s and no estimate).
            eta = float(elapsed) * (total - done) / done
            data['eta_sec'] = round(eta)
        if isinstance(eta, (int, float)) and eta > 0 and wait_sec:
            data['suggested_wait_calls'] = max(1, math.ceil(float(eta) / max(float(wait_sec), 1.)))
        data.setdefault('next_hint', 'wait_operation again; get_executor_status in between adds nothing')
    except Exception:
        pass
    return result


async def _await_operation(op, wait_sec):
    reporter = _start_reporter(op)
    try:
        return _with_wait_plan(await cad_executor.wait(op, wait_sec), wait_sec)
    finally:
        if reporter is not None:
            reporter.cancel()


async def _wait_operation(operation_id, wait_sec):
    """Return (tool name for content rendering, result) without touching COM."""
    if not isinstance(operation_id, str) or not operation_id:
        raise ValueError('operation_id is required')
    wait_sec = float(_default_wait() if wait_sec is None else wait_sec)
    if not 0 <= wait_sec <= MAX_WAIT_SEC:
        raise ValueError(f'wait_sec must be in [0, {MAX_WAIT_SEC:g}]')
    # A client that cuts a call may restart the server when it does: never wait longer than it holds one.
    wait_sec = min(wait_sec, _wait_limit())
    op = cad_executor.find(operation_id)
    if op is not None:
        reporter = _start_reporter(op) if wait_sec > 0 else None
        try:
            result = _with_wait_plan(await cad_executor.wait(op, wait_sec, withdraw_queued=False), wait_sec)
        finally:
            if reporter is not None:
                reporter.cancel()
        # A finished operation is rendered as its original tool, images included.
        return (op.name if op.response.done() else 'wait_operation'), result
    from .automation.operation_results import OperationResultError
    try:
        saved = await asyncio.to_thread(cad_executor.results.get, operation_id)
    except OperationResultError as exc:
        return 'wait_operation', failure(exc.code, str(exc), operation_id=operation_id)
    if saved is not None:
        return saved['tool'], saved['result']
    status = cad_executor.status(operation_id)
    record = status.get('operation')
    if record is None:
        return 'wait_operation', failure('OPERATION_NOT_FOUND', 'No such operation in this MCP process or the session journal',
                                         operation_id=operation_id)
    state = record.get('status')
    known = {'operation_id': operation_id, 'tool': record.get('tool'), 'status': state,
             'result_available': False, 'result_summary': record.get('result_summary')}
    if state == 'RUNNING' and status.get('owner_alive'):
        return 'wait_operation', {'success': True, 'error_code': 0, 'error_name': 'swSuccess',
            'message': 'The operation runs in another MCP process; its full result is delivered there',
            'data': {**known, 'next': 'wait_operation'}}
    if state == 'RUNNING':
        return 'wait_operation', failure('OUTCOME_UNKNOWN', 'The MCP process that owned this operation exited before it returned',
                                         cause='MCP_OWNER_PROCESS_EXITED', **known)
    finished = (bool((record.get('result_summary') or {}).get('success')) and
                state in {'COMPLETED', 'RECONCILED', 'CANCELLED'})
    return 'wait_operation', {'success': finished, 'error_code': 0 if finished else -1,
        'error_name': 'swSuccess' if finished else (
            (record.get('result_summary') or {}).get('error_name') or
            ('OPERATION_RESULT_UNAVAILABLE' if state in {'COMPLETED', 'RECONCILED'} else str(state))),
        'message': 'The operation ended in an earlier MCP process; only its journal summary remains',
        'data': known}


def _cancel_operation(arguments):
    """Ask the running operation (or a queued one) to stop between two native calls. COM-free."""
    operation_id = arguments.get('operation_id')
    if operation_id is not None and (not isinstance(operation_id, str) or not operation_id):
        raise ValueError('operation_id is the id of a RUNNING answer')
    answer = cad_executor.cancel(operation_id)
    if answer is None:
        return failure('OPERATION_NOT_FOUND', 'No running operation in this MCP process' if operation_id is None else
                       'No such operation in this MCP process', operation_id=operation_id)
    if answer.get('cancel_requested'):
        message = ('Asked to stop: checks, builds, motion sweeps, exports and scripts that call progress() stop '
                   'before their next native call; the native call that runs now ends first. Collect the answer with '
                   'wait_operation')
        answer['next'] = 'wait_operation'
    elif answer.get('finished'):
        message = f"The operation had already ended ({answer['status']}): collect it with wait_operation"
        answer['next'] = 'wait_operation'
    else:
        message = 'The queued operation was withdrawn; nothing reached SolidWorks'
    return {'success': True, 'message': message, 'error_code': 0, 'error_name': 'swSuccess', 'data': answer}


def _schema_types(spec):
    kinds = spec.get('type') if isinstance(spec, dict) else None
    return set(kinds if isinstance(kinds, list) else [kinds] if kinds else [])


def _legacy_shapes(name, arguments):
    """Older call shapes mapped onto the flat schemas (no nested unions) the tools now advertise."""
    arguments = dict(arguments)
    if name == 'execute_model_code' and isinstance(arguments.get('observe'), list):
        views = arguments.pop('observe')
        arguments['observe'] = True
        names = [v for v in views if isinstance(v, str)]
        cameras = [v for v in views if isinstance(v, dict)]
        if names:
            arguments.setdefault('observe_views', names)
        if cameras:
            arguments.setdefault('observe_cameras', cameras)
    if name == 'observe_model' and isinstance(arguments.get('views'), list):
        cameras = [v for v in arguments['views'] if isinstance(v, dict)]
        if cameras:
            arguments['views'] = [v for v in arguments['views'] if not isinstance(v, dict)] or None
            if arguments['views'] is None:
                del arguments['views']
            arguments['cameras'] = list(arguments.get('cameras') or []) + cameras
    if name == 'observe_model':
        # The short shapes of the picture options.
        for key in ('hide', 'opaque', 'highlight', 'components', 'bodies'):
            if isinstance(arguments.get(key), str) and not arguments[key].lstrip().startswith('['):
                arguments[key] = [arguments[key]]
        if isinstance(arguments.get('pose'), str) and not arguments['pose'].lstrip().startswith('{'):
            arguments['pose'] = {'name': arguments['pose']}
        if isinstance(arguments.get('section'), str) and arguments['section'].upper() in ('X', 'Y', 'Z'):
            arguments['section'] = {'axis': arguments['section'].upper()}
        labels = arguments.get('labels')
        if labels is True or labels in ('all', '*'):
            arguments['labels'] = {'*': ''}
        elif isinstance(labels, list) and all(isinstance(item, str) for item in labels):
            arguments['labels'] = {item: '' for item in labels}
        elif labels is False:
            del arguments['labels']
    if name == 'inspect_model' and arguments.get('printability') is True:
        arguments['printability'] = {}
    if name == 'inspect_model' and arguments.get('printability') is False:
        del arguments['printability']
    if name == 'inspect_model' and arguments.get('smoothness') is True:
        arguments['smoothness'] = {}
    if name == 'inspect_model' and arguments.get('smoothness') is False:
        del arguments['smoothness']
    if name == 'execute_model_code' and isinstance(arguments.get('accept_warnings'), list):
        arguments['accept_warnings'] = [{'warning_id': item} if isinstance(item, str) else item
                                        for item in arguments['accept_warnings']]
    if name == 'compare_mesh':
        if isinstance(arguments.get('reference_mesh'), (list, dict)):
            # reference_mesh=[paths] or {component: path} is reference_meshes.
            arguments.setdefault('reference_meshes', arguments.pop('reference_mesh'))
        if isinstance(arguments.get('reference_meshes'), (list, dict)):
            from .reference_set import as_items
            arguments['reference_meshes'] = as_items(arguments['reference_meshes'])
        for key in ('include', 'exclude', 'accept'):
            if isinstance(arguments.get(key), list):
                arguments[key] = [{'bbox': item} if isinstance(item, list) else item for item in arguments[key]]
    placement = arguments.get('placement')
    if name == 'image_to_sketch' and isinstance(placement, dict) and isinstance(placement.get('image_anchor'), list):
        # image_anchor [x, y] is image_anchor "pixel_point" with that pixel_point.
        arguments['placement'] = {**placement, 'image_anchor': 'pixel_point', 'pixel_point': placement['image_anchor']}
    return arguments


def _coerce_arguments(name, schema, arguments):
    """Arguments with JSON text turned back into the declared arrays, objects, booleans and numbers.

    Some MCP clients drop the type of a parameter whose schema they cannot convert and then send
    an array as its JSON text; the call should still work. Returns (arguments, coerced names).
    """
    properties = (schema or {}).get('properties') or {}
    coerced = []
    fixed = dict(arguments or {})
    for key, value in list(fixed.items()):
        spec = properties.get(key)
        if not isinstance(spec, dict) or not isinstance(value, str):
            continue
        kinds = _schema_types(spec)
        if 'string' in kinds:
            continue
        text = value.strip()
        if text[:1] in '[{' and (kinds & {'array', 'object'} or not kinds):
            try:
                fixed[key] = json.loads(text)
                coerced.append(key)
            except ValueError:
                pass
        elif 'boolean' in kinds and text.lower() in {'true', 'false'}:
            fixed[key] = text.lower() == 'true'
            coerced.append(key)
        elif kinds & {'number', 'integer'}:
            try:
                number = float(text)
            except ValueError:
                continue
            fixed[key] = int(number) if 'integer' in kinds and number.is_integer() else number
            coerced.append(key)
    return _legacy_shapes(name, fixed), coerced


@server.call_tool(validate_input=False)
async def _mcp_call_tool(name: str, arguments: dict):
    """MCP entry: rename known aliases, refuse unknown keys, repair client-side argument encodings,
    validate against the schema, dispatch."""
    import jsonschema
    from .argument_check import ARGUMENT_NOTES, ArgumentError, check
    # When a request reached the server, to tell a client-side queue (calls sent beside
    # wait_operation were answered only after it) from a wait inside the server.
    received = time.time()
    inner = (arguments or {}).get('name') if name == 'expert_tools' else None
    logger.info('Request received: %s%s at %.3f', name, f' ({inner})' if inner else '', received)
    notes_token = ARGUMENT_NOTES.set(None)
    try:
        tool = _full_tool(name) or await server._get_cached_tool_definition(name)
        arguments = dict(arguments or {})
        # Every tool takes the token of the lease, also where its schema does not repeat it.
        lease_token = (arguments.pop('lease_token') if 'lease_token' in arguments and tool is not None and
                       'lease_token' not in ((tool.inputSchema or {}).get('properties') or {}) else None)
        if tool is not None:
            # Loose legacy schemas accept any key and their handlers read only the ones they know:
            # an unknown key is refused here for every tool, before it can be dropped silently.
            try:
                arguments = check(name, tool.inputSchema, arguments)
            except ArgumentError as exc:
                return _executor_content(name, failure('INVALID_ARGUMENT', str(exc), **exc.details))
            arguments, coerced = _coerce_arguments(name, tool.inputSchema, arguments)
            try:
                jsonschema.validate(instance=arguments, schema=tool.inputSchema)
            except jsonschema.ValidationError as exc:
                from .program_limits import schema_problem
                where = '.'.join(str(p) for p in exc.absolute_path) or '(arguments)'
                return _executor_content(name, failure(
                    'INVALID_ARGUMENT', f'Input validation error at {where}: {schema_problem(exc)}',
                    parameter=where, **({'coerced_from_text': coerced} if coerced else {}),
                    hint='expert_tools(action="describe", name=...) or the tool schema shows the expected shape'))
        if isinstance(lease_token, str) and lease_token:
            arguments['lease_token'] = lease_token
        return await call_tool(name, arguments)
    finally:
        ARGUMENT_NOTES.reset(notes_token)
        logger.info('Request answered: %s%s after %.3f s', name, f' ({inner})' if inner else '',
                    time.time() - received)


async def call_tool(name: str, arguments: dict):
    """Dispatch one MCP call and leave a trace line: tool, duration, answer size, outcome."""
    started = time.perf_counter()
    rendered = await _dispatch_tool(name, arguments)
    try:
        traced, traced_arguments = name, arguments or {}
        if name == 'expert_tools' and traced_arguments.get('action', 'list') == 'call':
            traced, traced_arguments = traced_arguments.get('name') or name, traced_arguments.get('arguments') or {}
        content = getattr(rendered, 'content', None) or []
        result = getattr(rendered, 'structuredContent', None)
        data = (result or {}).get('data') or {}
        operation_id = (data.get('executor') or {}).get('operation_id') or data.get('operation_id')
        operation = cad_executor.find(operation_id) if operation_id else None
        session_trace.record(
            traced, traced_arguments, result,
            time.perf_counter() - started,
            sum(len(getattr(item, 'text', '') or '') for item in content),
            sum(1 for item in content if getattr(item, 'type', '') == 'image'),
            operation={'tool': operation.name, 'mode': operation.arguments.get('mode')}
                      if operation is not None else None)
    except Exception:
        logger.debug('Session trace failed', exc_info=True)
    return rendered


def _dispatch_com_free(name, arguments):
    """A tool that needs no SolidWorks. An exception no handler expected is answered as that of a CAD call (E4)."""
    try:
        return dispatch_new_tool(sw_automation, name, arguments)
    except (ValueError, SessionBusy, RequestConflict):
        raise                                   # worded by _dispatch_tool
    except Exception as exc:
        logger.error('Tool error: %s\n%s', exc, traceback.format_exc())
        return sw_automation._error(
            'INTERNAL_ERROR', f'Unhandled tool error ({type(exc).__name__}): {exc}',
            details={'exception_type': type(exc).__name__, 'log_file': str(LOG_FILE)})


async def _dispatch_tool(name: str, arguments: dict):
    """Keep transport and COM-free analysis responsive while the STA is busy."""
    arguments = dict(arguments or {})
    timeout = arguments.pop('execution_timeout_sec', None)
    # How the views travel shapes the answer only: never part of the request identity or the handler arguments.
    images = arguments.pop('return_images', None)
    # The token of the session lease belongs to the caller, not to the request.
    lease_token = arguments.pop('lease_token', None) if name != 'restart_solidworks' else None
    try:
        if name == 'expert_tools':
            try:
                nested = arguments.get('arguments')
                if isinstance(nested, dict) and 'lease_token' in nested and arguments.get('name') != 'restart_solidworks':
                    nested = dict(nested)
                    lease_token = nested.pop('lease_token') or lease_token
                    arguments['arguments'] = nested
                resolved = _resolve_expert(arguments)
            except Exception as exc:
                # A schema error names the argument instead of printing the whole schema.
                where = '.'.join(str(part) for part in getattr(exc, 'absolute_path', None) or [])
                from .program_limits import schema_problem
                text = schema_problem(exc) if hasattr(exc, 'validator') else getattr(exc, 'message', None) or str(exc)
                return _executor_content(name,failure('INVALID_ARGUMENT', f'{where}: {text}' if where else text,
                    **({'hint': 'expert_tools(action="describe", name=...) shows the expected arguments'}
                       if hasattr(exc, 'absolute_path') else {}),
                    **(getattr(exc, 'details', None) or {})))
            if isinstance(resolved,tuple):
                if lease_token and 'lease_token' not in resolved[1]:
                    resolved = (resolved[0], {**resolved[1], 'lease_token': lease_token})
                return await _dispatch_tool(*resolved)
            return _executor_content(name,resolved)
        if name == 'image_to_sketch':
            from .model_weights import ModelWeightsError, preflight_vectorization_request
            try:
                await asyncio.to_thread(preflight_vectorization_request, arguments)
            except ModelWeightsError as exc:
                return _executor_content(name, sw_automation._error(
                    exc.code, str(exc), stage='model_preflight', recoverable=True,
                    details=exc.details, recommended_actions=exc.actions))
        if name in {'execute_python', 'execute_python_async'} and (arguments.get('ui_guard') or {}):
            validate_policy(arguments['ui_guard'])
        if name == 'get_executor_status':
            status = cad_executor.status(arguments.get('operation_id'),
                                         include_result=bool(arguments.get('verbose')))
            reader = sw_automation._runtime.reader_snapshot()
            if not status.get('busy') and reader.get('progress'):
                # Progress of a finished operation: its age is not a stall.
                reader['progress'].pop('warning', None)
                reader['progress']['finished'] = True
            if (reader.get('progress') or {}).get('stdout_tail'):
                # The output lines of a script once: active.progress has all 30 while it runs, the
                # last lines of a finished script stay short here.
                if status.get('active'):
                    reader['progress'].pop('stdout_tail')
                else:
                    from .automation.python_output import clip_tail
                    reader['progress']['stdout_tail'] = clip_tail(reader['progress']['stdout_tail'])
            result = {'success': True, 'message': 'Executor status', 'error_code': 0,
                      'error_name': 'swSuccess', 'data': {**status,
                          'server': server_state(), 'memory': solidworks_memory(),
                          # R5: who holds the session lease, if anyone.
                          **({'session_owner': _session_owner()} if _session_owner() else {}),
                          # R3: a dialog in the way and whether the window answers, while a call runs.
                          **({'solidworks': _solidworks_facts()} if status.get('worker_busy') else {}),
                          'client': {**_client_info(), 'long_waits': _long_waits(),
                                     'default_wait_sec': _default_wait(), 'max_wait_sec': _wait_limit(),
                                     'schema_profile': schema_profile(_client_name()),
                                     'inline_images': _inline_images(), 'return_images': _image_mode(),
                                     'transport': _client_transport()},
                          'processes': process_snapshot(),
                          'reader': reader}}
        elif name == 'get_session_report':
            result = {'success': True, 'message': 'Session report from the local call trace', 'error_code': 0,
                      'error_name': 'swSuccess',
                      'data': {**session_report(session_trace.snapshot()),
                               'trace_file': str(session_trace.path) if session_trace.path else None,
                               'server': server_state()}}
        elif name == 'wait_operation':
            rendered_as, result = await _wait_operation(arguments.get('operation_id'), arguments.get('wait_sec'))
            original = cad_executor.find(arguments.get('operation_id'))
            attach_recovery(rendered_as, getattr(original, 'arguments', None), result)
            # The views of a finished operation travel as its own call asked (return_images).
            return await asyncio.to_thread(_executor_content, rendered_as, result,
                                           getattr(original, 'image_mode', None) or None)
        elif name == 'cancel_operation':
            result = _cancel_operation(arguments)
        elif name in {'list_jobs', 'get_job_result'}:
            if name == 'list_jobs':
                data = {'jobs': cad_executor.list_jobs()}
            else:
                job_id = arguments.get('job_id')
                wait_sec = float(arguments.get('timeout') or 0)
                if not job_id or not 0 <= wait_sec <= 60:
                    raise ValueError('job_id is required; timeout must be in [0, 60]')
                until = time.monotonic() + min(wait_sec, SYNC_WAIT_SEC)
                while True:
                    data = cad_executor.status(job_id, include_result=True)
                    op = data.get('operation') or {}
                    if op.get('status') not in {'QUEUED', 'RUNNING'} or time.monotonic() >= until:
                        break
                    await asyncio.sleep(min(.05, max(0, until-time.monotonic())))
                if data.get('operation') is None:
                    return _executor_content(name, failure('JOB_NOT_FOUND', 'Operation was not retained', job_id=job_id))
            op = data.get('operation') or {}
            success = (op.get('status') not in {'OUTCOME_UNKNOWN', 'RETURNED_LATE', 'NOT_EXECUTED', 'ROLLBACK_UNCONFIRMED'} and
                       (op.get('result') or {}).get('success', True))
            result = {'success': success, 'message': 'Executor jobs', 'error_code': 0 if success else -1,
                      'error_name': 'swSuccess' if success else op.get('status'), 'data': data}
        elif name == 'get_request_status':
            key = arguments.get('idempotency_key')
            if not isinstance(key, str) or not key or len(key) > 256:
                raise ValueError('idempotency_key is required (1–256 characters)')
            receipt = await asyncio.to_thread(RequestJournal().get, key)
            result = {'success': True, 'message': 'Durable request receipt; no CAD execution',
                      'error_code': 0, 'error_name': 'swSuccess', 'data': {'receipt': receipt}}
        elif name == 'session_lease' and arguments.get('action') == 'acquire' and arguments.get('wait_sec'):
            result = await _wait_for_lease(arguments)
        elif _is_com_free(name, arguments):
            result = await asyncio.to_thread(_dispatch_com_free, name, arguments)
        elif name == 'get_model_context' and (cached := _cached_context(arguments)) is not None:
            # Asked once: the operation may end between two looks (28.12.2026: RESULT_SERIALIZATION_ERROR of no answer).
            result = cached
        elif name == 'image_to_sketch' and not _is_effectively_mutating(name, arguments):
            result = await asyncio.to_thread(_dispatch_offline_worker, sw_automation, name, arguments)
        else:
            request_spec(name, arguments)  # Validate durable identity before queuing.
            wait_sec = _sync_wait(timeout)
            leased = _lease_refusal(name, arguments, lease_token) if name != 'restart_solidworks' else None
            held = {'lease_token': lease_token} if lease_token else {}
            if leased is not None:
                result = leased
            elif name == 'execute_python_async':
                code = arguments.get('code')
                if not code:
                    raise ValueError('code is required')
                # The budget feeds the UI watchdog; it does not cancel the job.
                runtime_hint = min(1800., float((arguments.get('budget') or {}).get('max_elapsed_sec', 1800)))
                op = cad_executor.submit(name, arguments,
                    lambda: _execute_cad_request('execute_python', arguments, **held), runtime_hint, detached=True)
                result = {'success': True, 'message': 'Queued on the shared STA owner; collect with wait_operation',
                          'error_code': 0, 'error_name': 'swSuccess',
                          'data': {'job_id': op.id, 'operation_id': op.id, 'status': 'QUEUED',
                                   'next': 'wait_operation'}}
            elif name == 'restart_solidworks' and _leased_by_other(arguments.get('lease_token')):
                result = _leased_failure(arguments.get('lease_token'))
            elif name == 'restart_solidworks' and arguments.get('force') not in (None, False):
                if arguments.get('force') is not True or not isinstance(arguments.get('unconditional', False), bool) or (
                        set(arguments) - {'force', 'unconditional', 'min_stuck_sec', 'discard_unsaved', 'reopen',
                                          'lease_token'}):
                    raise ValueError('restart_solidworks force=true takes unconditional, min_stuck_sec, '
                                     'discard_unsaved and reopen')
                ended, paths, active_path = await asyncio.to_thread(_force_restart, arguments)
                if not ended.get('success'):
                    result = ended
                else:
                    keep = paths if arguments.get('reopen', True) is not False else []
                    op = cad_executor.submit('restart_solidworks', arguments,
                                             lambda: sw_automation.start_after_termination(keep, active_path),
                                             maintenance=True)
                    result = await _await_operation(op, wait_sec)
                    if isinstance(result, dict):
                        result.setdefault('data', {})['terminated'] = ended['data']
            elif name == 'restart_solidworks':
                discard = arguments.get('discard_unsaved', False)
                save = arguments.get('save_unsaved', False)
                reopen = arguments.get('reopen', True)
                if (not all(isinstance(flag, bool) for flag in (discard, save, reopen)) or
                        set(arguments) - {'discard_unsaved', 'save_unsaved', 'reopen', 'force', 'unconditional',
                                          'min_stuck_sec', 'lease_token'}):
                    raise ValueError('restart_solidworks accepts boolean discard_unsaved, save_unsaved and reopen')
                # Recovery tooling runs in a quarantined session and keeps its journal.
                op = cad_executor.submit(name, arguments,
                                         lambda: sw_automation.restart_solidworks(discard_unsaved=discard,
                                                                                  save_unsaved=save,
                                                                                  reopen=reopen),
                                         maintenance=True)
                result = await _await_operation(op, wait_sec)
            elif name == 'reconcile_session':
                operation_id = arguments.get('operation_id')
                if not operation_id:
                    raise ValueError('operation_id is required')
                op = cad_executor.submit(name, arguments, _reconcile_native, recovery_id=operation_id)
                result = await _await_operation(op, wait_sec)
            else:
                op = cad_executor.submit(name, arguments,
                                         lambda: _execute_cad_request(name, arguments, **held))
                op.image_mode = images or ''
                result = await _await_operation(op, wait_sec)
        if isinstance(result, dict) and result.get('error_name') == 'SESSION_QUARANTINED':
            result.setdefault('data', {}).update(_quarantine_facts())
        if name == 'get_model_context' and not ((result or {}).get('data') or {}).get('cache'):
            _remember_context(arguments, result)
        attach_recovery(name, arguments, result)
        return await asyncio.to_thread(_executor_content, name, result, images)
    except (ValueError, SessionBusy, RequestConflict) as exc:
        code = (exc.code if isinstance(exc, RequestConflict) else
                'SESSION_QUARANTINED' if isinstance(exc, SessionQuarantined)
                else 'CAD_SESSION_BUSY' if isinstance(exc, SessionBusy) else 'INVALID_ARGUMENT')
        details = dict(getattr(exc, 'details', None) or {})
        if code == 'SESSION_QUARANTINED':
            details.update(_quarantine_facts())
        return _executor_content(name, attach_recovery(name, arguments, failure(code, str(exc), **details)))


def _attach_closed_dialogs(result):
    """A3: What's Wrong windows a preflight or postflight of this call closed, with the errors they listed."""
    closed = _take_closed_dialogs()
    if closed and isinstance(result, dict):
        data = result.setdefault('data', {})
        if isinstance(data, dict):
            data['closed_dialogs'] = list(data.get('closed_dialogs') or []) + closed
    return result


# D5: tools that only read a part named by document_path leave the active document as they found it (activated: true
# with active_restored in the answer); preview restores by itself; execute_model_code edit and revert restore after
# their receipt in _execute_cad_request, create leaves its new part active.
RESTORE_ACTIVE_TOOLS = {'get_model_context', 'observe_model', 'inspect_model', 'compare_reference', 'compare_mesh',
                        'section_reference', 'probe_reference', 'probe_model', 'export_model'}


def _server_targeted(name):
    """Whether the server serves document_path of this tool (H-01): filled when the tool schemas are built."""
    if not SERVER_TARGETED_TOOLS:
        _all_tools()
    return name in SERVER_TARGETED_TOOLS


def _activate_document_path(name, arguments):
    """The document of document_path becomes active before the tool runs.

    None when the call may go on; otherwise a refusal, and nothing was done: an invalid path, a document that cannot
    be opened, or one that did not become active (DOCUMENT_MISMATCH). Tools that read document_path themselves are
    not served here; close_document closes the document of its path without activating it.
    """
    path = (arguments or {}).get('document_path')
    if path is None or name == 'close_document' or not _server_targeted(name):
        return None
    from .automation.shape_observation import activate_target, canonical_path
    from .shape_program import ProgramError
    if not isinstance(path, str) or not path.strip() or not Path(path).is_absolute():
        return sw_automation._error('INVALID_PATH', 'document_path must be the absolute path of a saved document; '
                                    'nothing was done', details={'argument': 'document_path', 'document_path': path})
    try:
        activate_target(sw_automation, path)
    except ProgramError as exc:
        return sw_automation._error(exc.code, f'{exc}; nothing was done',
                                    details={'document_path': path, **(exc.details or {})})
    active, _ = sw_automation.get_active_doc()
    active_path = str(sw_automation._get_doc_path(active) or '') if active is not None else ''
    if not active_path or canonical_path(active_path) != canonical_path(path):
        return sw_automation._error('DOCUMENT_MISMATCH', 'document_path did not become the active document; nothing '
                                    'was done', details={'document_path': path, 'active_document': active_path or None})
    return None


def _restore_previous_active(result):
    from .automation.shape_observation import restore_previous_active
    restored = restore_previous_active(sw_automation)
    if restored and isinstance(result, dict):
        data = result.setdefault('data', {})
        if isinstance(data, dict):
            data.update(restored)


_LAST_SEEN = {'state': None}
FOREIGN_DOCUMENTS_LIMIT = 64


def _solidworks_state():
    """What another client would change between two calls of this server:
    the SolidWorks process, the open documents and the save time of their files. None when it cannot be read."""
    app = getattr(sw_automation, '_sw_app', None)
    if app is None:
        return None
    try:
        from .automation.com_utils import app_scope, com_get
        from .automation.session_identity import solidworks_processes
        pids = sorted(int(item['pid']) for item in solidworks_processes())
        names = []
        # Read before and after every call: one by one the paths of 25 documents took 2.2 s each time (30.12.2026).
        with app_scope(app):
            for doc in list(com_get(app, 'GetDocuments', default=None) or [])[:FOREIGN_DOCUMENTS_LIMIT]:
                path = str(com_get(doc, 'GetPathName', default='') or '')
                names.append(path or 'unsaved: ' + str(com_get(doc, 'GetTitle', default='') or ''))
        stamps = {}
        for path in names:
            if not path.startswith('unsaved: '):
                try:
                    stamps[path] = os.stat(path).st_mtime_ns
                except OSError:
                    pass
        return {'pids': pids, 'documents': sorted(names), 'stamps': stamps}
    except Exception:
        return None


def foreign_activity(before, now):
    """What changed in SolidWorks between the end of the last call of this server and this one: another client or the
    user (17.12: the last call before the agent worked on another project, 23 documents open; 18.12: SolidWorks was
    restarted between two calls). None when nothing did, or when either state is unknown."""
    if not before or not now:
        return None
    found = {}
    if before['pids'] and now['pids'] and before['pids'] != now['pids']:
        found['solidworks_restarted'] = True
    opened = sorted(set(now['documents']) - set(before['documents']))
    closed = sorted(set(before['documents']) - set(now['documents']))
    saved = sorted(path for path, stamp in now['stamps'].items()
                   if path in before['stamps'] and before['stamps'][path] != stamp)
    if opened and not found.get('solidworks_restarted'):
        found['documents_opened'] = opened[:12]
    if closed and not found.get('solidworks_restarted'):
        found['documents_closed'] = closed[:12]
    if saved:
        found['files_saved'] = saved[:12]
    if not found:
        return None
    found['advice'] = ('another client or the user changed SolidWorks since the last call of this server: read '
                       'get_model_context again before an edit; for long work take a session_lease')
    return found


def _execute_cad_request(name, arguments, lease_token=None):
    native_args = dict(arguments)
    native_args.pop('idempotency_key', None)
    sw_automation._target_activated = None
    sw_automation._previous_active = None
    # Nothing from an earlier call is reported here. The preflight of execute_request (shape and
    # keyed mutations) runs before _call_tool_direct: what it closes is reported with this answer.
    _take_closed_dialogs()
    _note_open_documents()
    # What this call opens belongs to the lease its token names.
    from .automation.session_owner import live_owner
    sw_automation._lease_token = lease_token
    under_lease = live_owner() is not None
    # H-25: changes made in SolidWorks by someone else since the last call of this server.
    now = _solidworks_state() if _LAST_SEEN['state'] or under_lease else None
    foreign = foreign_activity(_LAST_SEEN['state'], now) if _LAST_SEEN['state'] else None
    result = execute_request(sw_automation, name, arguments,
                             lambda: _call_tool_direct(name, native_args))
    running = isinstance(result, dict) and isinstance(result.get('data'), dict) and \
        result['data'].get('status') == 'RUNNING'
    # A call still running changes SolidWorks on its own: the next call compares nothing.
    _LAST_SEEN['state'] = None if running else _solidworks_state()
    if under_lease and now and _LAST_SEEN['state']:
        from .automation.lease_work import note_opened
        note_opened(now['documents'], _LAST_SEEN['state']['documents'], name, lease_token)
    if foreign and isinstance(result, dict) and isinstance(result.get('data'), dict):
        result['data']['foreign_activity'] = foreign
    activated = getattr(sw_automation, '_target_activated', None)
    if activated is not None and isinstance(result, dict) and isinstance(result.get('data'), dict):
        # Tools addressed by document_path report whether they switched the active document.
        result['data']['activated'] = activated
    _note_other_documents(name, arguments, result)
    if _restores_active_after_mutation(name, arguments, result):
        # An edit or revert of another part by document_path gives the document the
        # call found active back (after the receipt has read the edited part), so the next call without
        # document_path works on what the user had active (PREV-05: the next script ran on the edited wheel).
        _restore_previous_active(result)
    return _attach_closed_dialogs(result)


def _note_other_documents(name, arguments, result):
    """An assembly the call saved by itself because only its parts were rebuilt (auto_saved), and the
    open assemblies that use the part an edit changed, each with its revision now (affected_assemblies)."""
    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, dict) or data.get('native_outcome_unknown'):
        return
    from .automation.document_refresh import affected_assemblies, take_note
    for key, value in take_note(sw_automation).items():
        data.setdefault(key, value)
    changed = (data.get('document') if name == 'execute_model_code' and result.get('success') and
               data.get('status') in {'NATIVE_GEOMETRY_UPDATED', 'NATIVE_GEOMETRY_REVERTED', 'NATIVE_GEOMETRY_CREATED'}
               else None)
    if isinstance(changed, str) and changed.lower().endswith('.sldprt') and getattr(sw_automation, '_sw_app', None):
        try:
            from .automation.com_utils import app_scope
            with app_scope(sw_automation._sw_app):
                found = affected_assemblies(sw_automation, changed)
        except Exception:
            return
        if found:
            data['affected_assemblies'] = found


def _note_open_documents():
    """R1: the saved documents open before each CAD call, for a forced restart that opens them again.

    The live acceptance of 13.12.2026 restarted SolidWorks under a part opened by open_document and opened nothing
    again: the documents were noted only when memory was read (after a script or a build), and the hung call never
    got there. A few COM reads on the STA; nothing when SolidWorks is not connected or does not answer.
    """
    app = getattr(sw_automation, '_sw_app', None)
    if app is None:
        return
    try:
        from .automation.com_utils import app_scope
        from .automation.session_identity import note_documents
        with app_scope(app):
            note_documents(app)
    except Exception:
        pass


def _restores_active_after_mutation(name, arguments, result):
    """Whether a shape mutation gives the previously active document back (R4 p. 4): edit and revert only (create
    makes a new part active on purpose, preview restores by itself), and never after an unknown outcome, when the
    next call has to reconcile the edited part first."""
    if name != 'execute_model_code' or (arguments or {}).get('mode') not in {'edit', 'revert'}:
        return False
    if not getattr(sw_automation, '_target_activated', None) or not isinstance(result, dict):
        return False
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    error = data.get('error') if isinstance(data.get('error'), dict) else {}
    # sta_executor.failure() names the code in result['error_name'], a structured error in data.error.code (the
    # review of 6.46.0rc21: only the second was read, so an unknown outcome still gave the active document back).
    codes = {error.get('code'), result.get('error_name')}
    return not (data.get('native_outcome_unknown') or
                codes & {'REQUEST_OUTCOME_UNKNOWN', 'ROLLBACK_UNCONFIRMED', 'OUTCOME_UNKNOWN'})


def _call_tool_direct(name: str, arguments: dict):
    """Handle MCP tool calls"""
    token = None
    lease = None
    rebuild_scope = None
    try:
        logger.info(f"Tool: {name}, Args: {arguments}")

        mutating = _is_effectively_mutating(name, arguments)
        if _is_com_free(name, arguments):
            return dispatch_new_tool(sw_automation, name, arguments)
        if name != "execute_python_async" and (
                mutating or name in {"take_screenshot", "section_screenshot",
                                     "set_view_orientation", "present_model"}):
            lease = SessionLease().acquire()
        offline_analysis = (name == "image_to_sketch" and not mutating)
        isolated_native_body = (
            name == "compare_body_silhouette_to_image" and
            str((arguments or {}).get("candidate_source") or
                "native_mesh").lower() == "native_mesh")
        # Detect a modal before any document snapshot can block in COM.
        # Diagnostics are needed exactly when the UI is blocked: never gate them.
        preflight = (None if name in {'recover_environment', 'get_environment_status'} else
                     sw_automation.ui_preflight(name, arguments, mutating=True))
        if preflight is not None:
            return preflight
        # The document of document_path is active before anything else
        # reads the active document (the assembly gate below included); a refusal leaves everything as it was.
        refused = _activate_document_path(name, arguments)
        if refused is not None:
            return refused
        # A tool for the bodies, sketches or features of a part is refused
        # with ASSEMBLY_NOT_SUPPORTED while an assembly is active, before it reads or changes anything.
        refusal = assembly_gate(sw_automation, name, arguments)
        if refusal is not None:
            return refusal
        if name not in {'recover_environment', 'get_environment_status', 'execute_python_async',
                        'restart_solidworks'} and not offline_analysis:
            # A3: a rebuild error must not open What's Wrong while the server works (restored in finally).
            rebuild_scope = suppress_rebuild_dialogs(sw_automation)
        snapshot_required = mutating and name != 'observe_model'
        before_snapshot = (_offline_snapshot() if
                           (offline_analysis or isolated_native_body or not snapshot_required) else
                           sw_automation._document_snapshot())
        before_metrics = sw_automation._runtime.report()
        token = sw_automation._runtime.begin_tool(
            name, arguments or {}, before_snapshot)

        if name in FIRST_GEOMETRY_TOOLS and mutating:
            doc = sw_automation.app.ActiveDoc if sw_automation.app else None
            if doc is not None and not sw_automation._get_doc_path(doc):
                save_path = (arguments or {}).get("save_path")
                if save_path:
                    saved = sw_automation.save_document(save_path)
                    if not saved.get("success"):
                        sw_automation._runtime.finish_tool(
                            token, False, sw_automation._document_snapshot())
                        return saved
                elif not (arguments or {}).get("allow_unsaved_document", False):
                    blocked = sw_automation._error(
                        "DOCUMENT_UNSAVED",
                        "First sketch/body mutation requires save_path or "
                        "allow_unsaved_document=true",
                        recommended_actions=[
                            "Provide an absolute .SLDPRT save_path to preserve progress."])
                    sw_automation._runtime.finish_tool(
                        token, False, sw_automation._document_snapshot())
                    return blocked

        # -------------------- Connection --------------------
        if name == "connect_solidworks":
            result = sw_automation.connect()

        elif name == "get_solidworks_info":
            info = get_solidworks_info()
            result = {
                "success": info["found"],
                "message": f"SolidWorks {'found' if info['found'] else 'not found'}",
                "error_code": 0 if info["found"] else 105,
                "error_name": "swSuccess" if info["found"] else "swSolidWorksNotFound",
                "data": info
            }

        elif name == "get_environment_status":
            result = _get_environment_status()

        # -------------------- Documents --------------------
        elif name == "create_new_part":
            result = sw_automation.create_new_part()

        elif name == "create_new_assembly":
            result = sw_automation.create_new_assembly()

        elif name == "open_document":
            result = sw_automation.open_document(arguments.get("filepath", ""),
                                                 external_references=arguments.get("external_references", "skip"))

        elif name == "save_document":
            # Rules a call deferred (colour_rules="defer") are painted before the part is saved.
            deferred_colours = _apply_deferred_colours()
            result = sw_automation.save_document(arguments.get("filepath"))
            if deferred_colours and isinstance(result, dict):
                result.setdefault('data', {})['colour_rules'] = deferred_colours
            _warn_new_problems_on_save(result)

        elif name == "close_document":
            # H-01: the document of document_path, found by its path; the active one without it.
            result = sw_automation.close_document(arguments.get("save", False),
                                                  document_path=arguments.get("document_path"))

        elif name == "get_document_info":
            result = sw_automation.get_document_info()

        elif name == "list_open_documents":
            result = sw_automation.list_open_documents()

        # -------------------- Sketch --------------------
        elif name == "create_sketch":
            result = sw_automation.create_sketch(arguments.get("plane", "Front"))

        elif name == "create_sketch_on_face":
            result = sw_automation.create_sketch_on_face(
                arguments.get("x", 0), arguments.get("y", 0),
                arguments.get("z", 0), arguments.get("unit"))

        elif name == "draw_line":
            result = sw_automation.draw_line(
                arguments.get("x1", 0), arguments.get("y1", 0),
                arguments.get("x2", 100), arguments.get("y2", 0),
                arguments.get("unit"))

        elif name == "draw_circle":
            result = sw_automation.draw_circle(
                arguments.get("x", 0), arguments.get("y", 0),
                arguments.get("radius", 25), arguments.get("unit"))

        elif name == "draw_rectangle":
            result = sw_automation.draw_rectangle(
                arguments.get("x1", -50), arguments.get("y1", -25),
                arguments.get("x2", 50), arguments.get("y2", 25),
                arguments.get("unit"))

        elif name == "draw_arc":
            result = sw_automation.draw_arc_center(
                arguments.get("cx", 0), arguments.get("cy", 0),
                arguments.get("radius", 25), arguments.get("start_angle", 0),
                arguments.get("end_angle", 90), arguments.get("unit"))

        elif name == "draw_polygon":
            result = sw_automation.draw_polygon(
                arguments.get("cx", 0), arguments.get("cy", 0),
                arguments.get("radius", 25), arguments.get("sides", 6),
                arguments.get("unit"))

        elif name == "sketch_contour":
            result = sw_automation.sketch_contour(
                plane=arguments.get("plane"),
                segments=arguments.get("segments"),
                face_ray=arguments.get("face_ray"),
                add_to_db=arguments.get("add_to_db", True),
                close=arguments.get("close", True),
                unit=arguments.get("unit"))

        # -------------------- Basic Features --------------------
        elif name == "extrude_sketch":
            result = sw_automation.extrude_sketch(
                arguments.get("depth", 10),
                arguments.get("both_directions", False),
                arguments.get("unit"))

        elif name == "cut_extrude":
            result = sw_automation.cut_extrude(
                arguments.get("depth", 10),
                arguments.get("through_all", False),
                arguments.get("both_directions", False),
                arguments.get("unit"))

        elif name == "advanced_extrude":
            result = sw_automation.advanced_extrude(
                sketch_name=arguments.get("sketch_name"),
                end_condition=arguments.get("end_condition", "blind"),
                depth=arguments.get("depth", 10),
                direction_flip=arguments.get("direction_flip", False),
                offset_reverse=arguments.get("offset_reverse", False),
                translate_surface=arguments.get("translate_surface", False),
                merge=arguments.get("merge", True),
                start_condition=arguments.get("start_condition", "sketch_plane"),
                start_offset=arguments.get("start_offset", 0),
                flip_start_offset=arguments.get("flip_start_offset", False),
                ref_face_ray=arguments.get("ref_face_ray"),
                start_face_ray=arguments.get("start_face_ray"),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                auto_flags=arguments.get("auto_flags", False),
                expected_bbox=arguments.get("expected_bbox"),
                expected_merge_bodies=arguments.get("expected_merge_bodies"),
                unit=arguments.get("unit"))

        elif name == "advanced_cut":
            result = sw_automation.advanced_cut(
                sketch_name=arguments.get("sketch_name"),
                end_condition=arguments.get("end_condition", "blind"),
                depth=arguments.get("depth", 10),
                direction_flip=arguments.get("direction_flip", False),
                offset_reverse=arguments.get("offset_reverse", False),
                translate_surface=arguments.get("translate_surface", False),
                start_condition=arguments.get("start_condition", "sketch_plane"),
                start_offset=arguments.get("start_offset", 0),
                flip_start_offset=arguments.get("flip_start_offset", False),
                ref_face_ray=arguments.get("ref_face_ray"),
                start_face_ray=arguments.get("start_face_ray"),
                scope_bodies=arguments.get("scope_bodies"),
                normal_cut=arguments.get("normal_cut", False),
                optimize_geometry=arguments.get("optimize_geometry", False),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                auto_flags=arguments.get("auto_flags", False),
                expected_bbox=arguments.get("expected_bbox"),
                expected_merge_bodies=arguments.get("expected_merge_bodies"),
                unit=arguments.get("unit"))

        elif name == "fillet_edges":
            result = sw_automation.fillet_edges(
                radius=arguments.get("radius", 2),
                edge_rays=arguments.get("edge_rays"),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                unit=arguments.get("unit"))

        elif name == "chamfer_edges":
            result = sw_automation.chamfer_edges(
                distance=arguments.get("distance", 2),
                angle=arguments.get("angle", 45),
                edge_rays=arguments.get("edge_rays"),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                unit=arguments.get("unit"))

        elif name == "revolve_boss":
            result = sw_automation.revolve_boss(
                sketch_name=arguments.get("sketch_name"),
                angle=arguments.get("angle", 360),
                axis_name=arguments.get("axis_name"),
                reverse=arguments.get("reverse", False),
                merge=arguments.get("merge", True),
                thin=arguments.get("thin", False),
                thin_thickness=arguments.get("thin_thickness", 1),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                unit=arguments.get("unit"),
                cut=arguments.get("cut", False))

        elif name == "shell":
            result = sw_automation.shell(
                thickness=arguments.get("thickness", 2),
                face_rays=arguments.get("face_rays"),
                outward=arguments.get("outward", False),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                unit=arguments.get("unit"))

        elif name == "reference_plane":
            result = sw_automation.reference_plane(
                source=arguments.get("source"),
                source_ray=arguments.get("source_ray"),
                offset=arguments.get("offset", 10),
                reverse=arguments.get("reverse", False),
                feature_name=arguments.get("feature_name"),
                unit=arguments.get("unit"))

        elif name == "reference_axis":
            result = sw_automation.reference_axis(
                entity_names=arguments.get("entity_names", []),
                feature_name=arguments.get("feature_name"))

        elif name == "linear_pattern":
            result = sw_automation.linear_pattern(
                seed_features=arguments.get("seed_features", []),
                direction_edge_ray=arguments.get("direction_edge_ray"),
                direction_entity=arguments.get("direction_entity"),
                count=arguments.get("count", 3),
                spacing=arguments.get("spacing", 20),
                reverse=arguments.get("reverse", False),
                count2=arguments.get("count2", 1),
                spacing2=arguments.get("spacing2", 20),
                direction2_edge_ray=arguments.get("direction2_edge_ray"),
                direction2_entity=arguments.get("direction2_entity"),
                reverse2=arguments.get("reverse2", False),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                unit=arguments.get("unit"))

        elif name == "circular_pattern":
            result = sw_automation.circular_pattern(
                seed_features=arguments.get("seed_features", []),
                axis_entity=arguments.get("axis_entity"),
                axis_edge_ray=arguments.get("axis_edge_ray"),
                count=arguments.get("count", 4),
                angle=arguments.get("angle", 360),
                equal_spacing=arguments.get("equal_spacing", True),
                reverse=arguments.get("reverse", False),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                unit=arguments.get("unit"))

        elif name == "mirror_feature":
            result = sw_automation.mirror_feature(
                mirror_plane=arguments.get("mirror_plane"),
                mirror_face_ray=arguments.get("mirror_face_ray"),
                seed_features=arguments.get("seed_features"),
                mirror_bodies=arguments.get("mirror_bodies"),
                merge=arguments.get("merge", True),
                feature_name=arguments.get("feature_name"),
                auto_verify=arguments.get("auto_verify", True),
                unit=arguments.get("unit"))

        elif name == "export_file":
            result = sw_automation.export_file(arguments.get("filepath", ""))

        elif name == "list_features":
            result = _list_features_fixed()

        elif name == "delete_feature":
            # The public tool never cascades (A1); internal rollbacks call the method directly.
            result = sw_automation.delete_features(
                [arguments.get("name", "")],
                delete_absorbed=arguments.get("delete_absorbed", False),
                allow_cascade=arguments.get("allow_cascade", False),
                checkpoint=arguments.get("checkpoint", True))

        elif name == "rename_feature":
            result = sw_automation.rename_feature(
                arguments.get("old_name", ""), arguments.get("new_name", ""))

        elif name == "get_feature_status":
            result = sw_automation.get_feature_status(arguments.get("name", ""))

        # -------------------- Bodies --------------------
        elif name == "list_bodies":
            result = sw_automation.list_bodies(
                arguments.get("include_hidden", True), arguments.get("unit"))

        elif name == "show_body":
            result = sw_automation.set_body_visibility(
                arguments.get("name", ""), True)

        elif name == "hide_body":
            result = sw_automation.set_body_visibility(
                arguments.get("name", ""), False)

        elif name == "rename_body":
            result = sw_automation.rename_body(
                arguments.get("old_name", ""), arguments.get("new_name", ""))

        elif name == "set_body_transparency":
            result = sw_automation.set_body_transparency(
                arguments.get("name", ""), arguments.get("transparency", 0.5))

        elif name == "set_body_color":
            colors = arguments.get("colors")
            if colors:
                result = _set_body_colors(colors, arguments.get("transparency"))
            else:
                rgb = arguments.get("rgb")
                if isinstance(rgb, str):
                    from .automation.appearance import rgb_unit
                    rgb = list(rgb_unit(rgb))
                result = sw_automation.set_body_color(
                    arguments.get("name", ""), rgb, arguments.get("transparency"))
                if isinstance(result, dict) and result.get('success') and rgb is not None:
                    try:
                        result.setdefault('data', {})['faces_coloured'] = _paint_body_faces_by_name(
                            arguments.get("name", ""), rgb, arguments.get("transparency"))
                    except Exception as exc:
                        result.setdefault('data', {})['faces_not_coloured'] = str(exc)

        elif name == "set_face_colors":
            result = _set_face_colors(arguments.get("rules"), arguments.get("propagate_mirror", True),
                                      arguments.get("document_path"), keep=bool(arguments.get("keep", False)),
                                      keep_instance_colours=bool(arguments.get("keep_instance_colours", False)))

        elif name == "body_volume":
            result = sw_automation.body_volume(
                arguments.get("name"), arguments.get("unit"))

        elif name == "check_clearance":
            result = sw_automation.check_clearance(
                arguments.get("body_a", ""), arguments.get("body_b", ""),
                arguments.get("min_clearance"), arguments.get("unit"))

        # -------------------- Ray probing --------------------
        elif name == "probe_ray":
            result = sw_automation.probe_ray(
                arguments.get("origin"), arguments.get("direction"),
                arguments.get("sel_type", "face"),
                arguments.get("radius", 0.01), arguments.get("unit"))

        elif name == "probe_rays":
            result = sw_automation.probe_rays(
                arguments.get("rays", []), arguments.get("sel_type", "face"),
                arguments.get("radius", 0.01), arguments.get("unit"))

        elif name == "select_face_by_ray":
            result = sw_automation.select_face_by_ray(
                arguments.get("origin"), arguments.get("direction"),
                arguments.get("mark", 0), arguments.get("append", False),
                arguments.get("radius", 0.01), arguments.get("unit"))

        elif name == "probe_section":
            result = sw_automation.probe_section(
                axis=arguments.get("axis", "z"),
                value=arguments.get("value", 0),
                origin=arguments.get("origin"),
                n_rays=arguments.get("n_rays", 36),
                angle_start=arguments.get("angle_start", 0),
                angle_end=arguments.get("angle_end", 360),
                sel_type=arguments.get("sel_type", "face"),
                radius=arguments.get("radius", 0.01),
                unit=arguments.get("unit"))

        # -------------------- View / Screenshot --------------------
        elif name == "take_screenshot":
            result = sw_automation.take_screenshot(
                path=arguments.get("path", ""),
                orientation=arguments.get("orientation"),
                view_direction=arguments.get("view_direction"),
                up_direction=arguments.get("up_direction"),
                zoom_to_fit=arguments.get("zoom_to_fit", True),
                zoom_to_bodies=arguments.get("zoom_to_bodies"),
                zoom_bbox=arguments.get("zoom_bbox"),
                width=arguments.get("width"), height=arguments.get("height"),
                compress=arguments.get("compress", True),
                full_window=arguments.get("full_window", False),
                unit=arguments.get("unit"))

        elif name == "section_screenshot":
            result = sw_automation.section_screenshot(
                path=arguments.get("path", ""),
                plane=arguments.get("plane", "Front"),
                offset=arguments.get("offset", 0),
                flip=arguments.get("flip", False),
                orientation=arguments.get("orientation"),
                view_direction=arguments.get("view_direction"),
                up_direction=arguments.get("up_direction"),
                zoom_to_bodies=arguments.get("zoom_to_bodies"),
                zoom_bbox=arguments.get("zoom_bbox"),
                zoom_to_fit=arguments.get("zoom_to_fit", True),
                keep_section=arguments.get("keep_section", False),
                width=arguments.get("width"), height=arguments.get("height"),
                compress=arguments.get("compress", True),
                unit=arguments.get("unit"))

        elif name == "zoom_to":
            result = sw_automation.zoom_to(
                bodies=arguments.get("bodies"),
                feature=arguments.get("feature"),
                bbox=arguments.get("bbox"),
                margin=arguments.get("margin", 0.15),
                unit=arguments.get("unit"))

        elif name == "normal_to_sketch":
            result = sw_automation.orient_normal_to_active_sketch(
                zoom_to_fit=arguments.get("zoom_to_fit", True),
                angular_tolerance_deg=arguments.get(
                    "angular_tolerance_deg"),
                prefer_native=arguments.get("prefer_native", True))

        elif name == "set_view_orientation":
            result = sw_automation.set_view_orientation(
                orientation=arguments.get("orientation", "isometric"),
                view_direction=arguments.get("view_direction"),
                up_direction=arguments.get("up_direction"),
                zoom_to_fit=arguments.get("zoom_to_fit", True))

        # -------------------- Sketch management --------------------
        elif name == "close_sketch":
            result = _close_sketch_handler()

        elif name == "get_sketch_status":
            result = _get_sketch_status_handler()

        # -------------------- Freeze bar --------------------
        elif name == "fix_freeze_bar":
            result = _fix_freeze_bar_handler()

        # -------------------- Utility --------------------
        elif name == "set_units":
            unit = arguments.get("unit", "mm")
            set_default_unit(unit)
            sw_automation._units.default_unit = unit
            result = {
                "success": True,
                "message": f"Default unit set to: {unit}",
                "error_code": 0, "error_name": "swSuccess",
                "data": {"unit": unit}
            }

        elif name == "execute_python":
            # code or script_path (exactly one) is checked inside: the answer names the argument.
            result = _execute_python_fixed(arguments.get("code"), arguments.get("ui_guard"),
                                           bool(arguments.get("checkpoint", False)),
                                           script_path=arguments.get("script_path"),
                                           args=arguments.get("args"),
                                           namespace=arguments.get("namespace", "fresh"),
                                           command_in_progress=arguments.get("command_in_progress", True),
                                           helpers=arguments.get("helpers"), post=arguments.get("post"),
                                           colour_rules=arguments.get("colour_rules", "changed"),
                                           document_path=arguments.get("document_path"))

        elif name == "execute_python_async":
            code = arguments.get("code", "")
            if not code:
                result = sw_automation._result(False, "Code is required",
                                               SwErrors.swInvalidInput)
            else:
                result = _execute_python_async(
                    code, arguments.get("ui_guard"), arguments.get("budget"),
                    bool(arguments.get("checkpoint", False)))

        elif name == "get_job_result":
            result = _get_job_result(arguments.get("job_id", ""),
                                     arguments.get("timeout", 0))

        elif name == "list_jobs":
            result = {
                "success": True, "message": f"{len(job_manager.list())} job(s)",
                "error_code": 0, "error_name": "swSuccess",
                "data": {"jobs": job_manager.list()}
            }

        elif name in NEW_TOOL_NAMES:
            if offline_analysis:
                result = _dispatch_offline_worker(
                    sw_automation, name, arguments)
            elif name == "image_to_sketch":
                result = _dispatch_two_phase_vector_commit(
                    sw_automation, arguments)
            elif name in {"compare_sketch_to_reference",
                           "compare_sketch_to_image"}:
                result = _dispatch_two_phase_sketch_comparison(
                    sw_automation, arguments)
            elif name == "compare_body_silhouette_to_image":
                if isolated_native_body:
                    result = _dispatch_two_phase_body_comparison(sw_automation, arguments)
                else:
                    result = _dispatch_two_phase_body_comparison(
                        sw_automation, arguments)
            elif name == "compare_sketches":
                result = _dispatch_two_phase_sketches_comparison(
                    sw_automation, arguments)
            else:
                result = dispatch_new_tool(sw_automation, name, arguments)

        else:
            result = sw_automation._result(False, f"Unknown tool: {name}",
                                           SwErrors.swUnknownError)

        if _outcome_unknown(result):
            result.setdefault("data", {})["native_outcome_unknown"] = True
        if name == 'execute_python' and not result.get('success'):
            # Arbitrary code may invalidate COM references or leave partial edits.
            # Return its evidence without a second CAD call masking the failure.
            elapsed = sw_automation._runtime.finish_tool(token, False, _offline_snapshot())
            token = None
            result.setdefault('data', {})['server_elapsed_ms'] = round(elapsed * 1000, 3)
            return result
        if (result.get("data") or {}).get("native_outcome_unknown"):
            # Never probe COM or attempt recovery after terminating its client.
            sw_automation._runtime.finish_tool(token, False, _offline_snapshot())
            token = None
            return result
        result = enrich_legacy_error(result)
        recovery_policy = (arguments or {}).get("recovery") or {}
        if (not result.get("success") and recovery_policy.get("auto_recover")
                and name in sw_automation.PLAN_OPERATIONS):
            recovered = sw_automation.recover_environment(
                {"op": name, "args": arguments}, max_retries=1)
            retry = (recovered.get("data") or {}).get("retry")
            if retry is not None:
                retry.setdefault("data", {})["automatic_recovery"] = {
                    "attempted": True, "attempts": 1,
                    "initial_error": result.get("data", {}).get("error"),
                    "recovery": recovered.get("data")}
                result = enrich_legacy_error(retry)
        if result.get("success") and name in {
                "save_document", "export_file"}:
            sw_automation._runtime.increment("files_saved")
        if result.get("success") and name in {"save_document", "export_bundle"}:
            snap = sw_automation._document_snapshot()
            if snap.get("solid_body_count", 0) > 0:
                import time as _time
                sw_automation._runtime.last_saved_body_at = _time.time()
        if name in RESTORE_ACTIVE_TOOLS or (name in DOCUMENT_PATH_RESTORES and (arguments or {}).get("document_path")):
            # H-01: save_document, export_file and get_document_info of another document give the active one back.
            _restore_previous_active(result)
        result = sw_automation.ui_postflight(
            name, result, mutating=mutating)
        after_snapshot = (_offline_snapshot() if
                          (offline_analysis or isolated_native_body or not snapshot_required) else
                          sw_automation._document_snapshot())
        elapsed = sw_automation._runtime.finish_tool(
            token, bool(result.get("success")), after_snapshot)
        token = None
        after_metrics = sw_automation._runtime.report()
        budget = (arguments or {}).get("budget") or {}
        violation = sw_automation._runtime.budget_violation(
            budget,
            rebuilds=after_metrics["rebuilds"] - before_metrics["rebuilds"],
            solver_time=(after_metrics["solver_time_sec"] -
                         before_metrics["solver_time_sec"]),
            rollbacks=after_metrics["rollbacks"] - before_metrics["rollbacks"])
        if violation:
            if violation.get("warn_only"):
                result.setdefault("data", {}).setdefault(
                    "warnings", []).append({"code": "BUDGET_EXCEEDED",
                                             **violation})
            else:
                result = sw_automation._error(
                    "BUDGET_EXCEEDED",
                    f"Budget limit exceeded: {violation['limit']}",
                    details={"budget": violation,
                             "operation_result": result})
        result.setdefault("data", {})["server_elapsed_ms"] = round(
            elapsed * 1000, 3)
        _attach_closed_dialogs(result)
        logger.info(f"Result: success={result['success']}")
        return result

    except SessionBusy as exc:
        return sw_automation._error("CAD_SESSION_BUSY", str(exc), recoverable=True)
    except asyncio.CancelledError:
        logger.info("Tool cancelled: %s", name)
        if token is not None:
            sw_automation._runtime.finish_tool(
                token, False, _offline_snapshot())
        raise
    except Exception as e:
        logger.error(f"Tool error: {e}\n{traceback.format_exc()}")
        if token is not None:
            sw_automation._runtime.finish_tool(
                token, False, _offline_snapshot())
        # E4: an exception no handler expected is a server error with its type, not a COM member mismatch.
        hresult = getattr(e, "hresult", None)
        unsigned = hresult & 0xffffffff if isinstance(hresult, int) else None
        code = ("COM_MEMBER_MISMATCH" if unsigned in {0x80020003, 0x80020006} else
                "COM_CALL_FAILED" if unsigned is not None else "INTERNAL_ERROR")
        result = sw_automation._error(
            code, f"Unhandled tool error ({type(e).__name__}): {e}", com_hresult=hresult,
            details={"exception_type": type(e).__name__, "log_file": str(LOG_FILE)})
        return result
    finally:
        restore_rebuild_dialogs(rebuild_scope, sw_automation)
        if lease is not None:
            lease.close()


# ============================================================================
# Execution context (shared by sync + async)
# ============================================================================

def _build_exec_context(sw_app, doc):
    """Build the exec() globals with SW objects, libraries and helpers."""
    import win32com.client
    import pythoncom
    import math
    import os as os_module

    return {
        # SolidWorks objects
        'sw': sw_app,
        'doc': doc,
        'automation': sw_automation,

        # COM libraries
        'win32com': win32com.client,
        'pythoncom': pythoncom,

        # Standard libraries
        'math': math,
        'os': os_module,
        'json': json,

        # COM helpers (hide SW2026 quirks)
        'com_get': com_get,
        'typed': typed,
        'select_by_id2': select_by_id2,
        'select_by_ray': select_by_ray,
        'get_modeler': get_modeler,
        'get_typed_module': get_typed_module,
        'detect_modal_dialog': detect_modal_dialog,
        # mm helpers for the common traps: closest_point, extreme_point, face_owner, body_by_name,
        # surface_kind, doc_title; robust_bbox for exact extents.
        **_com_helpers(),

        # Result placeholder
        'result': None,
    }


class _SwConstants:
    """swconst.<name>: a SolidWorks enum by name from swconst.tlb (swconst.swStepAP == 75).

    The type library is loaded on first use, also after an executor restart, so
    win32com.client.constants and this object agree.
    """

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        from .automation.com_utils import resolve_solidworks_constant
        try:
            return resolve_solidworks_constant(name)
        except LookupError as exc:
            raise AttributeError(f'{exc}: check the spelling (sw... prefix) in the SolidWorks API help') from None

    def __repr__(self):
        return '<SolidWorks constants (swconst.tlb)>'


def _faces(body):
    """Faces of a body as typed IFace2 objects (GetFaces through the right interface)."""
    body = typed(body, 'IBody2') or body
    return [typed(face, 'IFace2') or face for face in list(com_get(body, 'GetFaces') or [])]


def _save_as_copy(path, prefs=None):
    """Save the active document as a copy in the format of path's extension; prefs are system
    options set for this save and restored afterwards, e.g. {'swStepAP': 214, 'swStepExportAppearances': True}."""
    from .automation.export_options import save_as_copy
    return save_as_copy(sw_automation, path, prefs)


def _namespace_names():
    """Sorted names of the execute_python namespace (no SolidWorks needed)."""
    base = ['sw', 'doc', 'automation', 'win32com', 'pythoncom', 'math', 'os', 'json', 'com_get', 'typed',
            'select_by_id2', 'select_by_ray', 'get_modeler', 'get_typed_module', 'detect_modal_dialog', 'result',
            'ARGS', 'progress']
    try:
        return sorted(set(base) | set(_com_helpers()))
    except Exception:
        return sorted(base)


def _com_helpers():
    from .automation.com_helpers import HELPERS
    from .automation.model_inspection import robust_bbox
    from .automation.appearance import set_material_values, set_rgb
    from .automation.com_utils import array_r8, get_constants_module
    from win32com.client import VARIANT
    import win32com.client
    get_constants_module()       # Populates win32com.client.constants as well.
    from .automation.script_helpers import HELPERS as SCRIPT_HELPERS
    from .automation.extrude_checked import HELPERS as EXTRUDE_HELPERS
    # Features, bodies and measures, bodies with their names, tree operations.
    from .automation.build_helpers import HELPERS as BUILD_HELPERS
    # F2, F3: planes, curves, outlines and surfaces through the shape compiler's own builders.
    from .automation.build_surfaces import HELPERS as SURFACE_HELPERS
    # F5: edges, fillets and chamfers.
    from .automation.build_edges import HELPERS as EDGE_HELPERS
    # F8: the insert cut out of a copy of the host and its pocket with a clearance, and their checks.
    from .automation.insert_pocket import HELPERS as INSERT_HELPERS
    # F4: a boss or cut along a path sketch, checked against the path.
    from .automation.sweep_checked import HELPERS as SWEEP_HELPERS
    # F4 p. 4: a boss or cut revolved about an axis, checked against Pappus (the revolved cut needs Merge=True).
    from .automation.revolve_checked import HELPERS as REVOLVE_HELPERS
    # F4 p. 5: a boss or cut lofted through profile sketches, checked against the frustum of the sections.
    from .automation.loft_checked import HELPERS as LOFT_HELPERS
    # V4 and V3: principal curvatures at a point, a grid of samples over a face, ripples and edge continuity.
    from .automation.surface_checks import HELPERS as SURFACE_CHECK_HELPERS
    # Components placed by matrices, fixed, their bodies, clearance between them.
    from .automation.build_assembly import HELPERS as ASSEMBLY_HELPERS
    # AS4: mates made, checked and rolled back; ports of a part without a shape program.
    from .automation.assembly_mates import HELPERS as MATE_HELPERS
    from .automation.ports import HELPERS as PORT_HELPERS
    # AS5: motion of joints on body copies, the components inside subassemblies.
    from .automation.assembly_motion import HELPERS as MOTION_HELPERS
    # AS6: the part of a component edited in the context of the assembly (EditPart2, always left again).
    from .automation.assembly_parts import HELPERS as CONTEXT_HELPERS
    return {**HELPERS, **SCRIPT_HELPERS, **EXTRUDE_HELPERS, **BUILD_HELPERS, **SURFACE_HELPERS, **EDGE_HELPERS,
            **INSERT_HELPERS, **SWEEP_HELPERS, **REVOLVE_HELPERS, **LOFT_HELPERS, **SURFACE_CHECK_HELPERS, **ASSEMBLY_HELPERS, **MATE_HELPERS, **PORT_HELPERS, **MOTION_HELPERS, **CONTEXT_HELPERS,
            'robust_bbox': robust_bbox,
            'set_material_values': set_material_values,
            'set_rgb': lambda target, rgb, transparency=None: set_rgb(target, rgb, transparency, sw_automation),
            'faces': _faces, 'save_as_copy': _save_as_copy, 'swconst': _SwConstants(),
            'constants': win32com.client.constants, 'VARIANT': VARIANT, 'array_r8': array_r8}


def _paint_body_faces_by_name(body, rgb, transparency=None):
    """Write the body colour onto every face of the named body of the active part; face count."""
    from .automation.appearance import material_values, paint_body_faces
    doc, _ = sw_automation.get_active_doc()
    target = next((item for item in sw_automation._get_solid_bodies(doc) or []
                   if str(com_get(item, 'Name')) == body), None)
    return 0 if target is None else paint_body_faces(target, material_values(rgb, transparency))


def _set_body_colors(colors, transparency=None):
    """set_body_color for many bodies in one call: {body: rgb}; every write verified.

    The faces of each body take the colour too: a face colour from model.appearance or
    set_face_colors would otherwise still show over the new body colour.
    """
    from .automation.appearance import rgb_unit
    if not isinstance(colors, dict) or not colors:
        return failure('INVALID_ARGUMENT', 'colors is {body name: [r, g, b] or "#rrggbb"}')
    done, failed, faces = {}, {}, {}
    for body, rgb in colors.items():
        try:
            value = list(rgb_unit(rgb))
        except Exception as exc:
            failed[body] = str(exc)
            continue
        answer = sw_automation.set_body_color(body, value, transparency)
        if answer.get('success'):
            done[body] = '#' + ''.join(f'{int(round(v * 255)):02x}' for v in value)
            try:
                faces[body] = _paint_body_faces_by_name(body, value, transparency)
            except Exception as exc:
                failed[body] = f'body coloured, faces not: {exc}'
        else:
            failed[body] = answer.get('message')
    return {'success': not failed, 'error_code': 0 if not failed else -1,
            'error_name': 'swSuccess' if not failed else 'BODY_COLOR_FAILED',
            'message': f'{len(done)} bodies coloured' + (f', {len(failed)} failed' if failed else ''),
            'data': {'colored': done, 'faces_coloured': faces, **({'failed': failed} if failed else {})}}


def _set_face_colors(rules, propagate_mirror=True, document_path=None, keep=False, keep_instance_colours=False):
    """Face colour rules on the active (or named) part; see automation.appearance.paint_faces. keep=True keeps the
    rules in the part (D6): they colour new faces again after later changes. keep_instance_colours=True switches the
    propagation of visual properties off on the mirrors and patterns whose instances the rules colour (E5 p. 6)."""
    from .automation.appearance import _mirror_planes, paint_faces, validate_rules
    from .automation.colour_rules import keep_rules, rule_bodies
    from .automation.shape_observation import activate_target
    from .automation.shape_parametric import read_record
    from .automation.com_utils import read_scope
    from .shape_program import ProgramError
    try:
        checked = validate_rules(rules)
        if document_path:
            activate_target(sw_automation, document_path)
        doc, error = sw_automation.get_active_doc()
        if error:
            return error
        record = read_record(doc)
        with read_scope(sw_automation):
            # P2 p. 4: only the faces of the bodies these rules can colour are read (every face of the part was
            # read before: 58-77 s on the car body for 2-39 faces); a program's mirrors need every face (mirror copies).
            bodies = None if propagate_mirror and _mirror_planes(record) else rule_bodies(sw_automation, doc, checked)
            report = paint_faces(sw_automation, doc, record, checked, bool(propagate_mirror),
                                 bodies=sorted(bodies) if bodies is not None else None,
                                 keep_instance_colours=bool(keep_instance_colours))
        ok = not report['write_failed_count']
        message = f"{report['faces_painted']} of {report['faces_total']} faces coloured; "
        if keep:
            kept = keep_rules(doc, checked)
            report['kept_rules'] = len(kept)
            message += f'{len(kept)} rules kept in the part; save_document keeps the colours and the rules'
        else:
            message += 'save_document keeps the colours'
        return {'success': ok, 'error_code': 0 if ok else -1,
                'error_name': 'swSuccess' if ok else 'FACE_COLOR_UNVERIFIED', 'message': message, 'data': report}
    except ProgramError as exc:
        return failure(exc.code, str(exc), **exc.details)


def _take_closed_dialogs():
    take = getattr(sw_automation, 'take_closed_dialogs', None)
    return take() if callable(take) else None


FEATURE_TAIL = 24   # R6: the names of the last features of the tree, before and after a script.


def _tree_state():
    """(document, feature count, {solid body: (faces, box mm)}, update stamp, names of the last 24 features,
    {sheet body: (faces, box mm)} or None when the sheets were unreadable, the assembly state or None) of the active
    document, or None.

    Three reads per body and two per tail feature inside one command scope (about 0.1 s for 55 bodies). Sheets are
    kept apart from solids (6.45.0rc13): the solid changes keep their meaning, and a solid that a deleted face left
    open is a sheet afterwards, not a removed body. An assembly has no bodies of its
    own: its top-level components (path, placement, fixed, suppression, visibility, the state of their documents) and
    mates stand for them (assembly_reading.assembly_state).
    """
    try:
        doc = sw_automation.app.ActiveDoc if sw_automation.app else None
        if doc is None:
            return None
        from .automation.com_utils import is_rpc_disconnect, read_scope
        with read_scope(sw_automation):
            key = str(sw_automation._get_doc_path(doc) or sw_automation._get_doc_title(doc))
            count = int(com_get(doc, 'GetFeatureCount', default=0) or 0)
            stamp = int(com_get(doc, 'GetUpdateStamp', default=0) or 0)
            bodies, sheets, assembly = {}, {}, None
            kind = int(com_get(doc, 'GetType', default=0) or 0)
            if kind == 1:
                # Bodies in their typed interface: wrapped one by one 401 of them took 2.2 s, twice a script.
                from .automation.com_lists import SHEET, solid_bodies
                found = solid_bodies(doc)
                bodies = _body_facts(found if found is not None else sw_automation._get_solid_bodies(doc) or [])
                try:
                    found = solid_bodies(doc, SHEET)
                    sheets = _body_facts(found if found is not None else sw_automation._get_sheet_bodies(doc) or [])
                except Exception as exc:
                    if is_rpc_disconnect(exc):
                        raise
                    sheets = None
            elif kind == 2:
                try:
                    from .automation.assembly_reading import assembly_state
                    assembly = assembly_state(sw_automation, doc)
                except Exception as exc:
                    if is_rpc_disconnect(exc):
                        raise
                    assembly = None
            tail = _feature_tail(doc)
        return key, count, bodies, stamp, tail, sheets, assembly
    except Exception:
        return None


def _body_facts(items):
    """{name: (face count, box mm)} of bodies."""
    facts = {}
    for body in items:
        box = com_get(body, 'GetBodyBox', default=None)
        facts[str(com_get(body, 'Name'))] = (int(com_get(body, 'GetFaceCount', default=0) or 0),
                                             tuple(round(float(v) * 1000., 3) for v in box) if box else None)
    return facts


def _feature_tail(doc):
    """Names of the last FEATURE_TAIL features (FeatureByPositionReverse 0 is the last); None when unreadable."""
    try:
        names = []
        for index in range(FEATURE_TAIL):
            feature = com_get(doc, 'FeatureByPositionReverse', index, default=None)
            if feature is None:
                break
            names.append(str(com_get(feature, 'Name', default='') or ''))
        return tuple(names)
    except Exception:
        return None


def _health_due(before, after):
    """R6: the tree is checked after a script that changed the feature count or rebuilt the part (update stamp)."""
    if before is None or after is None or before[0] != after[0]:
        return False
    return before[1] != after[1] or (len(before) > 3 and len(after) > 3 and before[3] != after[3])


def _seed_health():
    try:
        from .automation.feature_health import seed_problems
        doc = sw_automation.app.ActiveDoc if sw_automation.app else None
        if doc is not None:
            seed_problems(sw_automation, doc)
    except Exception as exc:
        logger.info('Problems before the script unread: %s', exc)


COM_GONE = {0x80010108, 0x800706BA, 0x800706BE, 0x80010100, 0x800401FD}


def _attach_kernel_faults(changes, health=None):
    """R7: IBody2.Check3 of the solid bodies a script added, changed, renamed or closed from a sheet; faults go into
    changes.kernel_faults and make the feature health unhealthy. Nothing is read when no solid body changed."""
    names = _solids_touched(changes)
    if not names:
        return None
    try:
        from .automation.com_utils import read_scope
        from .automation.model_inspection import kernel_fault_brief
        doc = sw_automation.app.ActiveDoc if sw_automation.app else None
        if doc is None:
            return None
        unreadable = []
        with read_scope(sw_automation):
            found = kernel_fault_brief(sw_automation, doc, names, unreadable=unreadable)
    except Exception as exc:
        logger.info('Kernel check after the script unavailable: %s', exc)
        return None
    if unreadable:
        changes['kernel_unreadable'] = unreadable[:24]
    if found:
        changes['kernel_faults'] = found
        if isinstance(health, dict):
            health['kernel_faults'] = len(found)
            health['healthy'] = False
    return found


def _kernel_text(faults):
    return ('; '.join(f"{item['body']}: {item['count']} fault(s) ({', '.join(item.get('codes') or []) or '?'})"
                      for item in faults[:6]) +
            '. body_faults(body) names the faces; a Delete Face with a patch repairs one per pass')


def _post_after_failure(failed, exc, stage, post_steps, tree_before):
    """R6: what a failed script changed, as after a success (changes, feature_health), when SolidWorks still answers;
    post_state "unavailable" otherwise. On the car body three failed scripts deleted the plane PL_CHROME_L and nothing
    said so; the user found the broken sketch a day later."""
    if stage not in ('helpers', 'execute_python') or not post_steps or tree_before is None:
        return
    data = failed.setdefault('data', {})
    hresult = getattr(exc, 'hresult', None)
    try:
        facts = _solidworks_facts() or {}
    except Exception:
        facts = {}
    if (isinstance(hresult, int) and (hresult & 0xffffffff) in COM_GONE) or facts.get('responding') is False or \
            facts.get('dialogs'):
        data['post_state'] = 'unavailable'
        return
    try:
        _stage('post:tree_state')
        after = _tree_state()
        if after is None:
            data['post_state'] = 'unavailable'
            return
        changes = _tree_changes(tree_before, after) if 'changes' in post_steps else None
        health = None
        if 'health' in post_steps and _health_due(tree_before, after):
            _stage('post:health')
            health = _tree_health(tree_before, after)
        data['post_state'] = 'read'
        if changes and 'health' in post_steps:
            _attach_kernel_faults(changes, health)
        if changes:
            data['changes'] = changes
        if health:
            data['feature_health'] = health
        lines = []
        if changes:
            features = changes.get('features') or {}
            if features.get('before') != features.get('after'):
                lines.append(f"features {features.get('before')} -> {features.get('after')}")
            for key, label in (('features_added', 'added'), ('features_removed', 'removed'),
                               ('bodies_added', 'bodies added'), ('bodies_removed', 'bodies removed'),
                               ('bodies_changed', 'bodies changed'), ('became_sheet', 'became a sheet'),
                               ('became_solid', 'became a solid'), ('sheets_added', 'sheets added'),
                               ('sheets_removed', 'sheets removed'), ('sheets_changed', 'sheets changed')):
                if changes.get(key):
                    lines.append(f"{label}: " + ', '.join(str(item if isinstance(item, str) else item.get('to'))
                                                         for item in changes[key][:6]))
            if any(key in changes for key in ASSEMBLY_CHANGE_KEYS):
                from .automation.assembly_reading import changes_text
                lines.append('components ' + changes_text(changes, 6))
        if health:
            from .automation.feature_health import describe_new
            novel = describe_new(health)
            if novel:
                lines.append(novel)
        if changes and changes.get('kernel_faults'):
            lines.append('kernel faults: ' + _kernel_text(changes['kernel_faults']))
        if lines:
            head, _, rest = (failed.get('message') or '').partition('\n\n')
            failed['message'] = head + '\n\n=== The part changed before the failure ===\n' + '\n'.join(lines) + \
                ('\n\n' + rest if rest else '')
            error = data.get('error') if isinstance(data.get('error'), dict) else None
            if error is not None and isinstance(error.get('details'), dict):
                error['details']['script_state'] = 'PARTIAL_EFFECTS_FOUND'
    except Exception as read_error:
        logger.info('Tree after a failed script unreadable: %s', read_error)
        data['post_state'] = 'unavailable'


def _script_revision():
    """P1: the revision of the active part after a script (post=[..., "revision"]), for the next observe_model or
    export_model without a get_model_context in between; None when it cannot be read."""
    try:
        from .automation.com_utils import read_scope
        from .automation.shape_observation import document_revision
        from .automation.shape_parametric import read_record
        doc = sw_automation.app.ActiveDoc if sw_automation.app else None
        if doc is None:
            return None
        with read_scope(sw_automation):
            return document_revision(doc, read_record(doc))
    except Exception as exc:
        logger.info('Revision after the script unavailable: %s', exc)
        return None


def _memory_brief():
    """B4: SolidWorks memory for an execute_python answer, as builds report it: the private GB, and the warning with its
    reasons and action once it is high (the car body session reached about 10 GB across 815 scripts without seeing
    it)."""
    try:
        state = solidworks_memory(sw_automation.app) or {}
    except Exception:
        return None
    if not state.get('solidworks_private_gb'):
        return None
    brief = {'solidworks_private_gb': state['solidworks_private_gb'],
             **({'open_documents': state['open_documents']} if 'open_documents' in state else {})}
    if state.get('warning'):
        brief.update({key: state[key] for key in ('warning', 'reasons', 'action') if key in state})
    return brief


def _colour_rules_after(before, after, mode='changed', changes=None):
    """D6: a script that changed the tree of its part (features, bodies or a rebuild) gets the colour rules the part
    keeps applied again, so faces it made or rebuilt are coloured; None when nothing changed or no rules are kept.

    Mode "changed" (default) paints the faces of the bodies the script added or changed only (it was every face of the
    part after every change: 1-2 min on the car body); "all" every face; "defer" none now: save_document or
    apply_colour_rules paints them later.
    """
    if before is None or after is None or before[0] != after[0]:
        return None
    rebuilt = len(before) > 3 and len(after) > 3 and before[3] != after[3]
    if before[1] == after[1] and before[2] == after[2] and not rebuilt:
        return None
    try:
        from .automation.colour_rules import apply_kept, defer, read_rules
        from .automation.shape_parametric import read_record
        doc = sw_automation.app.ActiveDoc
        if mode == 'defer':
            if not read_rules(doc):
                return None
            defer(before[0], 'execute_python changed the part')
            return {'deferred': True, 'apply': 'save_document or apply_colour_rules paints the kept rules'}
        bodies = None
        if mode == 'changed':
            changes = changes if changes is not None else _tree_changes(before, after)
            touched = _solids_touched(changes or {})
            # P2 p. 4: an inside_outline rule colours what its rays see first; a body added, changed, moved or
            # removed under its outline can show or hide faces of bodies the script did not touch.
            from .colour_rules import outline_reach
            gone = set((changes or {}).get('bodies_removed') or []) | {
                item['from'] for item in (changes or {}).get('bodies_renamed') or [] if isinstance(item, dict)}
            changed = [after[2][name][1] for name in touched if name in after[2]] + \
                      [before[2][name][1] for name in touched | gone if name in before[2]]
            reach = outline_reach(_kept_rules_or_none(read_rules, doc),
                                  {name: facts[1] for name, facts in after[2].items()}, changed) if changed else set()
            bodies = sorted(touched | reach)
            if not bodies:
                return None
        try:
            record = read_record(doc)
        except Exception:
            record = None
        return apply_kept(sw_automation, doc, record, reason='execute_python changed the part', bodies=bodies)
    except Exception as exc:
        logger.info('Colour rules after execute_python unavailable: %s', exc)
        return None


def _kept_rules_or_none(read_rules, doc):
    """The colour rules kept in the part, [] when they cannot be read (apply_kept reports that itself)."""
    try:
        return read_rules(doc)
    except Exception as exc:
        logger.info('Colour rules unread for the outline reach: %s', exc)
        return []


def _warn_new_problems_on_save(result):
    """R6: a save of a part whose tree gained errors or warnings since this server last reported it says so (no
    refusal). Only for parts whose problems are known here: the What's Wrong list takes about 0.1 s."""
    if not isinstance(result, dict) or not result.get('success'):
        return
    try:
        from .automation.com_utils import read_scope
        from .automation.feature_health import _SEEN, _document_name, describe_new, remember_problems, whats_wrong
        doc = sw_automation.app.ActiveDoc if sw_automation.app else None
        if doc is None or _document_name(sw_automation, doc) not in _SEEN:
            return
        with read_scope(sw_automation):
            problems = whats_wrong(sw_automation, doc)
        new, _ = remember_problems(_document_name(sw_automation, doc), problems)
        if not new:
            return
        report = {'new_errors': [item for item in new if not item['warning']],
                  'new_warnings': [item for item in new if item['warning']]}
        text = describe_new(report)
        data = result.setdefault('data', {})
        data['new_problems'] = {key: value[:8] for key, value in report.items() if value}
        data.setdefault('warnings', []).append({'code': 'SAVED_WITH_NEW_PROBLEMS', 'message': text,
                                                'next': 'feature_health names them; restore_checkpoint undoes'})
        result['message'] = f"{result.get('message', 'Saved')}; saved with {text}"
    except Exception as exc:
        logger.info('Problems at save unread: %s', exc)


def _apply_deferred_colours():
    """Paint the kept colour rules of the active part when a call deferred them; None otherwise."""
    try:
        from .automation.colour_rules import apply_kept, take_deferred
        from .automation.shape_parametric import read_record
        doc = sw_automation.app.ActiveDoc if sw_automation.app else None
        if doc is None:
            return None
        reason = take_deferred(str(sw_automation._get_doc_path(doc) or sw_automation._get_doc_title(doc)))
        if reason is None:
            return None
        try:
            record = read_record(doc)
        except Exception:
            record = None
        return apply_kept(sw_automation, doc, record, reason='deferred by ' + reason)
    except Exception as exc:
        logger.info('Deferred colour rules not applied: %s', exc)
        return None


from .automation.assembly_reading import ASSEMBLY_CHANGE_KEYS  # noqa: E402  (AS1: the "=== Components ===" lines)
BODY_CHANGE_KEYS = ('bodies_added', 'bodies_removed', 'bodies_renamed', 'bodies_changed', 'became_sheet',
                    'became_solid', 'sheets_added', 'sheets_removed', 'sheets_renamed', 'sheets_changed')
# The "=== Bodies ===" lines of a script answer.
BODY_LINES = (('bodies_added', 'added'), ('bodies_removed', 'removed'), ('bodies_renamed', 'renamed'),
              ('became_sheet', 'became a sheet'), ('became_solid', 'became a solid'), ('sheets_added', 'sheets added'),
              ('sheets_removed', 'sheets removed'), ('sheets_renamed', 'sheets renamed'),
              ('name_lost', 'lost its own name (rename_body(now, was) gives it back)'))


def _body_item_text(item):
    """A body change for the "=== Bodies ===" lines: a name, {from, to} or {was, now} (name_lost)."""
    if isinstance(item, str):
        return item
    return f"{item.get('from', item.get('was'))} -> {item.get('to', item.get('now'))}"


def _body_set_changes(old, new):
    """(added, removed, renamed, {changed: detail}) between two {name: (faces, box mm)} maps; a body under a new name
    with the same faces and box is renamed."""
    removed, added = sorted(set(old) - set(new)), sorted(set(new) - set(old))
    renamed = []
    for name in list(removed):
        match = next((other for other in added if old[name][1] is not None and new[other] == old[name]), None)
        if match is not None:
            renamed.append({'from': name, 'to': match})
            removed.remove(name)
            added.remove(match)
    # A box that moved by round-off (0.0004 mm after breaking external references) is no
    # change; a change says what moved.
    detail = {}
    for name in sorted(set(old) & set(new)):
        (faces_before, box_before), (faces_after, box_after) = old[name], new[name]
        moved = (max(abs(a - b) for a, b in zip(box_before, box_after))
                 if box_before is not None and box_after is not None else None)
        if faces_before != faces_after or (moved is not None and moved > BOX_NOISE_MM) or \
                (moved is None and box_before != box_after):
            detail[name] = {'faces': [faces_before, faces_after],
                            **({'box_moved_mm': round(moved, 4)} if moved is not None else {})}
    return added, removed, renamed, detail


def _put_body_changes(changes, prefix, found):
    added, removed, renamed, detail = found
    changed = list(detail)
    for key, value in (('added', added), ('removed', removed), ('renamed', renamed), ('changed', changed)):
        if value:
            changes[f'{prefix}_{key}'] = value[:24]
    if detail:
        changes[f'{prefix}_changed_detail'] = {name: detail[name] for name in changed[:24]}


def _tree_changes(before, after):
    """C2: bodies added, removed and renamed (same faces and box under a new name) by a script.

    6.45.0rc13: sheet bodies apart (sheets_added, sheets_removed, sheets_renamed, sheets_changed), and a body that
    kept its name and changed kind is no removal: became_sheet (a solid a deleted face left open; through MCP it was
    reported removed) or became_solid (a sheet a fill or a knit closed). States without sheets (older snapshots) give
    the solid changes alone."""
    if before is None or after is None or before[0] != after[0]:
        return None
    old, new = before[2], after[2]
    old_sheets = before[5] if len(before) > 5 else None
    new_sheets = after[5] if len(after) > 5 else None
    sheets = old_sheets is not None and new_sheets is not None
    same_tail = len(before) < 5 or len(after) < 5 or before[4] == after[4]
    # The components and mates of an assembly.
    old_assembly = before[6] if len(before) > 6 else None
    new_assembly = after[6] if len(after) > 6 else None
    assembly = {}
    if old_assembly is not None and new_assembly is not None:
        from .automation.assembly_reading import assembly_changes
        assembly = assembly_changes(old_assembly, new_assembly)
    if before[1] == after[1] and old == new and same_tail and (not sheets or old_sheets == new_sheets) and \
            not assembly:
        return None
    became_sheet = sorted(name for name in set(old) - set(new)
                          if sheets and name in new_sheets and name not in old_sheets)
    became_solid = sorted(name for name in set(new) - set(old)
                          if sheets and name in old_sheets and name not in new_sheets)
    changes = {'features': {'before': before[1], 'after': after[1]},
               **({} if old_assembly is not None else {'bodies': {'before': len(old), 'after': len(new)}})}
    _put_body_changes(changes, 'bodies', _body_set_changes(
        {name: facts for name, facts in old.items() if name not in became_sheet},
        {name: facts for name, facts in new.items() if name not in became_solid}))
    if sheets:
        if old_sheets or new_sheets:
            changes['sheets'] = {'before': len(old_sheets), 'after': len(new_sheets)}
        _put_body_changes(changes, 'sheets', _body_set_changes(
            {name: facts for name, facts in old_sheets.items() if name not in became_solid},
            {name: facts for name, facts in new_sheets.items() if name not in became_sheet}))
        for key, value in (('became_sheet', became_sheet), ('became_solid', became_solid)):
            if value:
                changes[key] = value[:24]
    lost = _names_lost(before, after, changes)
    if lost:
        changes['name_lost'] = lost[:24]
    changes.update(_feature_names_changed(before, after))
    changes.update(assembly)
    if before[1] == after[1] and not assembly and not any(key in changes for key in BODY_CHANGE_KEYS + (
            'features_added', 'features_removed')):
        return None
    return changes


def _bare_name(name):
    """A body name without the [n] SolidWorks appends when one feature leaves several bodies."""
    text = str(name)
    if text.endswith(']') and '[' in text:
        head, _, tail = text.rpartition('[')
        if tail[:-1].isdigit():
            return head
    return text


def _box_overlap(a, b):
    """Intersection over union of two boxes (x0, y0, z0, x1, y1, z1 mm), each side padded by 0.001 mm (a sheet is
    flat); 0 when they do not meet."""
    if a is None or b is None:
        return 0.
    pad = .001
    lo = [max(a[i], b[i]) - pad for i in range(3)]
    hi = [min(a[i + 3], b[i + 3]) + pad for i in range(3)]
    if any(h <= l for l, h in zip(lo, hi)):
        return 0.
    inter = (hi[0] - lo[0]) * (hi[1] - lo[1]) * (hi[2] - lo[2])

    def size(box):
        return (box[3] - box[0] + 2 * pad) * (box[4] - box[1] + 2 * pad) * (box[5] - box[2] + 2 * pad)
    return inter / max(size(a) + size(b) - inter, 1e-12)


def _names_lost(before, after, changes):
    """Bodies that lost their name to a feature: [{was, now}]. A body without a name of
    its own is called after the last feature that changed it (6.46.0rc30: a cut renamed Blk to Cut-Extrude1): now is
    the name of a feature among the last ones of the tree (its [n] stripped), and the pair is a renamed body or a
    removed and an added body whose boxes overlap most (one each, of the same kind). was may be its feature's name too
    (extrude_checked(name=) names both); a default name (words and a number, such as Boss-Extrude1) that is a
    feature's name is not reported: that body never had a name of its own."""
    old_tail = set(before[4] or []) if len(before) > 4 else set()
    new_tail = set(after[4] or []) if len(after) > 4 else set()
    if not new_tail:
        return []
    features = old_tail | new_tail

    def lost(was, now):
        bare = _bare_name(was)
        default = bare in features and bool(re.match(r'^\D+\d+$', bare))
        return _bare_name(now) in new_tail and was != now and not default
    found = []
    for prefix, old, new in (('bodies', before[2], after[2]),
                             ('sheets', before[5] if len(before) > 5 else None, after[5] if len(after) > 5 else None)):
        if old is None or new is None:
            continue
        for item in changes.get(f'{prefix}_renamed') or []:
            if lost(item['from'], item['to']):
                found.append({'was': item['from'], 'now': item['to']})
        removed = [name for name in changes.get(f'{prefix}_removed') or [] if name in old]
        added = [name for name in changes.get(f'{prefix}_added') or [] if name in new]
        pairs = sorted(((_box_overlap(old[was][1], new[now][1]), was, now) for was in removed for now in added
                        if lost(was, now)), reverse=True)
        taken = set()
        for overlap, was, now in pairs:
            if overlap > 0 and was not in taken and now not in taken:
                taken.update((was, now))
                found.append({'was': was, 'now': now})
    return found


def _solids_touched(changes):
    """The solid bodies a script added, changed, renamed or closed from a sheet: the kernel check and the colour
    rules read these (both work on solid bodies)."""
    return (set(changes.get('bodies_added') or []) | set(changes.get('bodies_changed') or []) |
            {item['to'] for item in changes.get('bodies_renamed') or [] if isinstance(item, dict)} |
            set(changes.get('became_solid') or []))


def _feature_names_changed(before, after):
    """R6: features added and removed among the last FEATURE_TAIL of the tree; a removal further back is counted
    (features_removed_unnamed), and more additions than the tail holds too (features_added_more)."""
    old_tail = before[4] if len(before) > 4 else None
    new_tail = after[4] if len(after) > 4 else None
    if old_tail is None or new_tail is None:
        return {}
    net = after[1] - before[1]
    old_names, new_names = set(old_tail), set(new_tail)
    # Features that were in the old tail are still in the new one unless removed, except those pushed out of the
    # window by the features added after them.
    window = old_tail[:max(0, len(old_tail) - max(net, 0))]
    # The tails run from the last feature back. Features further back than the earliest old-tail feature that is
    # still there were in the tree before: a removal shifts them into the window, they were not added (6.45.0rc8
    # through MCP: deleting one sketch reported "Lights and Cameras" as added).
    anchor = next((new_tail.index(name) for name in reversed(old_tail) if name in new_names), len(new_tail))
    added = [name for index, name in enumerate(new_tail) if index < anchor and name not in old_names]
    removed = [name for name in window if name not in new_names]
    result = {}
    if added:
        result['features_added'] = added[:24]
        more = net + len(removed) - len(added)
        if len(added) >= len(new_tail) and more > 0:
            result['features_added_more'] = more
    if removed:
        result['features_removed'] = removed[:24]
    unnamed = len(added) - net - len(removed)
    if unnamed > 0:
        result['features_removed_unnamed'] = unnamed
    return result


BOX_NOISE_MM = 0.002   # Body boxes are read to 0.001 mm; a smaller move is round-off of a regenerated body.


def _tree_health(before, after=None):
    """feature_health summary after a script that changed the feature count of its document (A4) or rebuilt it (R6)."""
    after = after if after is not None else _tree_state()
    if not _health_due(before, after):
        return None
    try:
        from .automation.feature_health import feature_health, summary
        report = feature_health(sw_automation, sw_automation.app.ActiveDoc)
    except Exception as exc:
        logger.info('Feature health after execute_python unavailable: %s', exc)
        return None
    return {'feature_count': {'before': before[1], 'after': after[1]}, **summary(report)}


def _with_checkpoint(result, record):
    """execute_python answer with its checkpoint; a failure names the restore as the first action."""
    if record is None or not isinstance(result, dict):
        return result
    data = result.setdefault('data', {})
    data['checkpoint'] = record
    if not result.get('success'):
        from .error_actions import expert
        # The partial edits of the failed script are unsaved, and the checkpoint holds everything
        # the part had before it (unsaved changes included): restoring drops only the script's work.
        restore = expert('restore_checkpoint', 'Puts the part back as it was before this script',
                         checkpoint_id=record['checkpoint_id'], discard_unsaved=True)
        target = data['error'] if isinstance(data.get('error'), dict) else data
        target['recommended_actions'] = [restore] + [item for item in target.get('recommended_actions') or []
                                                     if item != restore]
    return result


def _abandoned_answer(stage):
    """R1 (6.46.0rc53): what the thread of an operation a forced restart answered returns; the executor drops it."""
    return {'success': False, 'error_code': -1, 'error_name': 'SOLIDWORKS_TERMINATED',
            'message': 'SolidWorks was ended while this operation ran; its late result is dropped',
            'data': {'stage': stage, 'abandoned': True}}


def _publish_script_output(event):
    """B1: the last lines and the counter of a running script into the progress of its operation."""
    event = dict(event)
    sw_automation._runtime.record_progress(event.pop('stage', 'execute_python'), **event)


RESULT_JSON_LIMIT = 64 * 1024


def _result_json(value):
    """A dict, list or number the script left in result, as JSON (result itself stays
    str(result), where a dict came with single quotes); None for other values or above 64 KB."""
    if isinstance(value, bool) or not isinstance(value, (dict, list, tuple, int, float)):
        return None
    try:
        text = json.dumps(value, default=str, allow_nan=False)
    except (TypeError, ValueError):
        return None
    if len(text) > RESULT_JSON_LIMIT:
        return None
    return json.loads(text)


def _document_brief(doc):
    """{path, title, type} of the document a script runs on (R4); None without one."""
    if doc is None:
        return None
    try:
        return {'path': str(sw_automation._get_doc_path(doc) or ''), 'title': str(sw_automation._get_doc_title(doc) or ''),
                'type': int(com_get(doc, 'GetType', default=0) or 0)}
    except Exception:
        return None


def _document_key(doc):
    try:
        return str(sw_automation._get_doc_path(doc) or sw_automation._get_doc_title(doc)) if doc is not None else None
    except Exception:
        return None


POST_STEPS = ('changes', 'health', 'colour_rules')
# Steps a caller asks for; not run by default (the revision of a large curved part can take
# tens of seconds, 39 ms on 819 features of simple pins).
POST_OPTIONAL = ('revision',)


def _stage(name):
    """Publish the stage of the running script (P4); telemetry never fails the call."""
    runtime = getattr(sw_automation, '_runtime', None)
    if runtime is None:
        return
    try:
        runtime.record_progress(name)
    except Exception:
        pass


def _execute_python_fixed(code: str = None, ui_guard=None, checkpoint=False, script_path=None, args=None,
                          namespace='fresh', command_in_progress=True, helpers=None, post=None,
                          colour_rules='changed', document_path=None) -> Dict:
    """Execute raw code on the STA owner with an optional UI-only watchdog.

    checkpoint=True copies the active saved part first (create_checkpoint); the answer carries
    the checkpoint and a failure names restore_checkpoint as the first recommended action.
    script_path runs a .py file under its own name, args reaches it as ARGS, namespace="session"
    keeps its global names for the next call, registered helpers run first (B2). The output is
    visible in RUNNING answers while the script runs; progress(done, total, label) adds a fraction (B1).

    command_in_progress (6.44.0rc6): the helpers and the script run inside one command scope
    (ISldWorks.CommandInProgress), where a COM call of a large part costs about 0.3 ms instead of 4;
    the COM objects a fresh namespace kept are released inside it too. Measured on SW2026
    (outputs/mcp644rc6/probe_scope.py): sketches, bosses, rebuilds, selection by ray, view captures,
    save, close and open behave the same inside, and undo is not grouped by the scope.
    """
    from .automation import abandoned, output_router, python_scripts
    from .automation.python_output import ScriptOutput
    guard = None
    output = ScriptOutput(publish=_publish_script_output)
    # Where the time of a call goes, and the stage a RUNNING answer shows.
    timings = {}
    started_at = time.perf_counter()

    def timed(name, mark):
        timings[name] = round((time.perf_counter() - mark) * 1000)
    captured_stdout, captured_stderr = output.stdout, output.stderr
    stage = 'compile_python'
    # R6: a failed script reads the tree too, so these exist before anything can fail.
    tree_before = None
    post_steps = set()
    checkpoint_record = None
    script_info = {}
    source = code if isinstance(code, str) else None

    def close_guard():
        # Consume ownership first: cleanup must never repeat or hide the cause.
        nonlocal guard
        current, guard = guard, None
        if current is None:
            return None
        try:
            return current.close()
        except Exception as exc:
            return {'cleanup_error': f'{type(exc).__name__}: {exc}'}

    try:
        # obj.MaterialPropertyValues = [...] becomes a VT_R8 array write with read-back: a plain
        # list or tuple silently stores garbage on SW2026.
        from .automation.appearance import guard_material_writes
        if not isinstance(command_in_progress, bool):
            from .shape_program import ProgramError
            raise ProgramError('INVALID_ARGUMENT', 'command_in_progress is true (the default) or false')
        source, filename = python_scripts.resolve_source(code, script_path)
        if filename != python_scripts.DEFAULT_FILENAME:
            script_info['script_path'] = filename
        extra_helpers = python_scripts.call_helpers(helpers)
        from .automation.colour_rules import COLOUR_MODES
        if colour_rules not in COLOUR_MODES:
            from .shape_program import ProgramError
            raise ProgramError('INVALID_ARGUMENT', 'colour_rules is ' + ', '.join(COLOUR_MODES))
        colour_mode = colour_rules
        if post is None:
            post_steps = set(POST_STEPS)
        elif isinstance(post, list) and all(step in POST_STEPS + POST_OPTIONAL for step in post):
            post_steps = set(post)
        else:
            from .shape_program import ProgramError
            raise ProgramError('INVALID_ARGUMENT', 'post is a list of ' + ', '.join(POST_STEPS + POST_OPTIONAL) +
                               ' ([] for none: a reading script needs no tree check)')
        compiled, material_writes = guard_material_writes(source, filename)
        stage = 'preflight'
        if ui_guard and ui_guard.get('enabled', True):
            guard = StaWatchdog(cad_executor.current_operation(), ui_guard, cad_executor.abandon)
            try:
                guard.start()
            except Exception as exc:
                return failure('WATCHDOG_PREFLIGHT_FAILED', str(exc), watchdog=close_guard())
        if not sw_automation.is_connected:
            r = sw_automation.connect()
            if not r["success"]:
                return r

        if document_path is not None:
            # The script runs on the part it names (it ran on whatever was active: after an
            # edit of the wheel the next script changed the wheel, and 74 of 105 car body scripts checked the title).
            from .automation.shape_observation import activate_target, canonical_path
            from .shape_program import ProgramError
            stage = 'activate_document'
            if not isinstance(document_path, str) or not Path(document_path).is_absolute():
                raise ProgramError('INVALID_PATH', 'document_path must be an absolute saved part path')
            activate_target(sw_automation, document_path)
            active = sw_automation.app.ActiveDoc if sw_automation.app else None
            if active is None or canonical_path(sw_automation._get_doc_path(active) or '') != canonical_path(document_path):
                raise ProgramError('DOCUMENT_MISMATCH', 'The part did not become the active document: '
                                   + str(sw_automation._get_doc_path(active) if active is not None else None))
        if checkpoint:
            stage = 'checkpoint'
            # P3/P4: a RUNNING answer names the stage while the copy of an unsaved part takes its 30-90 s.
            _stage('checkpoint')
            mark = time.perf_counter()
            made = sw_automation.create_checkpoint(label='before execute_python')
            timed('checkpoint', mark)
            if not made.get('success'):
                # The caller asked for a way back; without it the script does not run.
                made['message'] = 'No checkpoint, the script did not run: ' + str(made.get('message'))
                return made
            checkpoint_record = {key: made['data'][key] for key in
                                 ('checkpoint_id', 'document', 'method', 'unsaved_changes_included', 'elapsed_ms',
                                  'reused', 'hint') if key in made['data']}
            _stage('execute_python')

        active_doc = sw_automation.app.ActiveDoc if sw_automation.app else None
        document_info = _document_brief(active_doc)
        from .automation.com_utils import read_scope
        exec_globals = None
        with (read_scope(sw_automation) if command_in_progress else contextlib.nullcontext()):
            try:
                exec_globals = _build_exec_context(sw_automation.app, active_doc)
                exec_globals['progress'] = output.progress

                if guard:
                    exec_globals['com_get'] = guard.wrap_com_get(exec_globals['com_get'])
                stage = 'namespace'
                exec_globals, namespace_info, helpers_to_run = python_scripts.prepare_namespace(
                    exec_globals, namespace or 'fresh', _document_key(active_doc),
                    id(sw_automation.app) if sw_automation.app is not None else None, args, extra_helpers,
                    document_named=document_path is not None)
                if (namespace == 'session' or namespace_info.get('helpers') or namespace_info.get('call_helpers')
                        or args is not None):
                    script_info.update(namespace_info)
                mark = time.perf_counter()
                tree_before = _tree_state() if post_steps else None
                if tree_before is not None and 'health' in post_steps:
                    # R6: the problems of the part before the script, read once per part, so the health after it
                    # names only what the script brought.
                    _seed_health()
                timed('tree_before', mark)
                # 6.46.0rc53: the output of this thread only is captured (output_router); the streams of the process
                # are never swapped, so a thread a forced restart left behind cannot put them back under the next
                # script (14.12.2026: that script's print reached the MCP stdio stream and the client restarted).
                with output_router.capture(captured_stdout, captured_stderr):
                    stage = 'helpers'
                    mark = time.perf_counter()
                    if helpers_to_run:
                        _stage('helpers')
                    for record in helpers_to_run:
                        exec(record['code'], exec_globals)
                    if namespace == 'session':
                        python_scripts.helpers_ran([record for record in helpers_to_run
                                                    if record not in extra_helpers])
                    timed('helpers', mark)
                    stage = 'execute_python'
                    _stage('execute_python')
                    mark = time.perf_counter()
                    exec(compiled, exec_globals)
                    timed('script', mark)
                result_val = exec_globals.get('result')
                result_text = str(result_val) if result_val is not None else None
                result_json = _result_json(result_val)
                result_val = None
            finally:
                if exec_globals is not None and namespace != 'session' and not abandoned.is_abandoned():
                    # The COM objects the script kept are released here, inside the scope: outside it
                    # every release is a cross-process call as well.
                    exec_globals.clear()
        if abandoned.is_abandoned():
            # R1: a forced restart answered this operation while the script ran; its result is dropped, and the server's
            # work after the script (COM reads, colour rules, progress) would touch shared state. The UI watchdog is
            # its own process and closes.
            close_guard()
            return _abandoned_answer(stage)
        output.close()

        from .automation.python_diagnostics import clip_output
        stdout_text, stdout_path = clip_output(captured_stdout.getvalue(), 'stdout')
        stderr_text, stderr_path = clip_output(captured_stderr.getvalue(), 'stderr')
        watchdog_result = close_guard()
        if watchdog_result and watchdog_result.get('cleanup_error'):
            from .automation.python_diagnostics import execution_failure
            from .shape_program import ProgramError
            return _with_checkpoint(execution_failure(ProgramError('WATCHDOG_CLEANUP_FAILED',
                watchdog_result['cleanup_error']), 'post_execution', '',
                stdout_text, stderr_text, watchdog_result), checkpoint_record)

        # E2: the output travels once, in data.stdout; the message says how much there is.
        message_parts = []
        if stdout_text:
            lines_out = stdout_text.rstrip('\n').count('\n') + 1
            message_parts.append(f"Script finished: {lines_out} line(s) of output in data.stdout" +
                                 (f" (clipped; the whole text: {stdout_path})" if stdout_path else ''))
        if stderr_text:
            message_parts.append(f"=== Stderr ===\n{stderr_text.rstrip()}")
        if result_text is not None:
            message_parts.append(f"=== Result ===\n{result_text}")
        if not message_parts:
            message_parts.append("Code executed successfully (no output)")

        # P4: the server's own work after the script has stages of its own (no NO_PROGRESS_OBSERVED there) and
        # times in the answer; post=[...] leaves out what a reading script does not need.
        tree_after = changes = health = colours = None
        if post_steps:
            _stage('post:tree_state')
            mark = time.perf_counter()
            tree_after = _tree_state()
            timed('tree_after', mark)
        if 'changes' in post_steps:
            changes = _tree_changes(tree_before, tree_after)
        if 'health' in post_steps and _health_due(tree_before, tree_after):
            _stage('post:health')
            mark = time.perf_counter()
            health = _tree_health(tree_before, tree_after)
            timed('health', mark)
        if 'health' in post_steps and changes:
            mark = time.perf_counter()
            _attach_kernel_faults(changes, health)
            timed('kernel', mark)
        if 'colour_rules' in post_steps:
            _stage('post:colour_rules')
            mark = time.perf_counter()
            colours = _colour_rules_after(tree_before, tree_after, colour_mode,
                                          changes if 'changes' in post_steps else None)
            timed('colour_rules', mark)
        revision = None
        if 'revision' in post_steps:
            mark = time.perf_counter()
            revision = _script_revision()
            timed('revision', mark)
        memory = _memory_brief()
        from .automation.script_tips import tips
        better = tips(source)
        if better:
            message_parts.append('=== Tip ===\n' + '\n'.join(f"{tip['call']} (line {tip['line']}): {tip['use']}"
                                                            for tip in better))
        timings['total'] = round((time.perf_counter() - started_at) * 1000)
        if memory and memory.get('warning'):
            message_parts.append(f"=== Memory ===\nSolidWorks holds {memory['solidworks_private_gb']} GB "
                                 f"({memory['warning']}): {memory.get('action', '')}")
        if changes and any(key in changes for key in ASSEMBLY_CHANGE_KEYS):
            from .automation.assembly_reading import changes_text
            message_parts.append('=== Components ===\n' + changes_text(changes))
        if changes and any(key in changes for key, _ in BODY_LINES):
            message_parts.append('=== Bodies ===\n' + '; '.join(
                f"{label}: {', '.join(_body_item_text(item) for item in changes[key][:8])}"
                for key, label in BODY_LINES if changes.get(key)))
        if health and not health['healthy']:
            from .automation.feature_health import describe_new
            lines = []
            if health['error_count']:
                lines.append(f"{health['error_count']} feature(s) with errors: " +
                             ', '.join(f"{item['feature']} ({item.get('code_name', item['code'])})"
                                       for item in health.get('errors', [])[:6]))
            novel = describe_new(health)
            if novel:
                lines.append(novel)
            message_parts.append("=== Feature tree ===\n" + '\n'.join(lines or ['not healthy']))
        if changes and changes.get('kernel_faults'):
            message_parts.append('=== Kernel faults ===\n' + _kernel_text(changes['kernel_faults']))
        if changes and (changes.get('features_added') or changes.get('features_removed')):
            message_parts.append('=== Features ===\n' + '; '.join(
                f"{label}: {', '.join(changes[key][:8])}" for key, label in (
                    ('features_added', 'added'), ('features_removed', 'removed')) if changes.get(key)))
        return _with_checkpoint({
            "success": True,
            "message": "\n\n".join(message_parts),
            "error_code": 0, "error_name": "swSuccess",
            "data": {"stdout": stdout_text, "stderr": stderr_text,
                     **({"stdout_path": stdout_path} if stdout_path else {}),
                     **({"stderr_path": stderr_path} if stderr_path else {}),
                     "result": result_text,
                     **({"result_json": result_json} if result_json is not None else {}),
                     "watchdog": watchdog_result,
                     **({"script": script_info} if script_info else {}),
                     **({"changes": changes} if changes else {}),
                     **({"feature_health": health} if health else {}),
                     **({"colour_rules": colours} if colours else {}),
                     **({"memory": memory} if memory else {}),
                     **({"material_writes_guarded": material_writes} if material_writes else {}),
                     **({"post": sorted(post_steps)} if post is not None else {}),
                     **({"document": document_info} if document_info else {}),
                     **({"revision": revision} if revision else {}),
                     **({"tips": better} if better else {}),
                     "timings_ms": timings}
        }, checkpoint_record)

    except (Exception, SystemExit, KeyboardInterrupt) as e:
        if abandoned.is_abandoned():
            close_guard()
            return _abandoned_answer(stage)
        tb = traceback.format_exc()
        output.close()
        from .automation.python_diagnostics import execution_failure
        watchdog_result = close_guard()
        location = python_scripts.failure_location(e, source, [script_info.get('script_path')] +
                                                   python_scripts.helper_paths() + list(helpers or []))
        failed = execution_failure(e, stage, tb, captured_stdout.getvalue(), captured_stderr.getvalue(),
                                   watchdog_result, location=location)
        if script_info:
            failed.setdefault('data', {})['script'] = script_info
        from .automation.script_tips import tips
        better = tips(source)
        if better:
            failed.setdefault('data', {})['tips'] = better
        _post_after_failure(failed, e, stage, post_steps, tree_before)
        return _with_checkpoint(failed, checkpoint_record)

    finally:
        output.close()
        close_guard()


def _execute_python_async(code: str, ui_guard=None, budget=None, checkpoint=False) -> Dict:
    """Compatibility entry point: submit to the same owner, never a second COM thread."""
    arguments = {'code': code, 'ui_guard': ui_guard, 'budget': budget, 'checkpoint': checkpoint}
    op = cad_executor.submit('execute_python_async', arguments,
        lambda: _execute_cad_request('execute_python', arguments),
        min(1800., float((budget or {}).get('max_elapsed_sec', 1800))), detached=True)
    return {'success': True, 'message': 'Queued on the shared STA owner',
            'error_code': 0, 'error_name': 'swSuccess',
            'data': {'job_id': op.id, 'status': 'QUEUED'}}


def _get_job_result(job_id: str, timeout: float = 0) -> Dict:
    """Get async job status/result."""
    if not job_id:
        return sw_automation._result(False, "job_id is required",
                                     SwErrors.swInvalidInput)
    job = job_manager.wait(job_id, float(timeout or 0))
    if job is None:
        return sw_automation._result(False, f"Job '{job_id}' not found",
                                     SwErrors.swInvalidInput)

    d = job.to_dict()
    success = job.status in {"pending", "running", "done"}
    msg = f"Job {job.id}: {job.status}"
    if job.status == "done":
        parts = []
        if d["stdout"]:
            parts.append(f"=== Output ===\n{d['stdout'].rstrip()}")
        if d["stderr"]:
            parts.append(f"=== Stderr ===\n{d['stderr'].rstrip()}")
        if d["result"] is not None:
            parts.append(f"=== Result ===\n{d['result']}")
        if parts:
            msg += "\n\n" + "\n\n".join(parts)
    elif job.status in {"error", "blocked", "timeout"}:
        msg += f"\n\n{job.error}"

    return {
        "success": success, "message": msg,
        "error_code": 0 if success else 999,
        "error_name": "swSuccess" if success else "swUnknownError",
        "data": d
    }


# ============================================================================
# FIXED: list_features
# ============================================================================

def _list_features_fixed() -> Dict:
    """
    List all features in the active document.
    One walk inside a command scope (feature_index.tree_entries) that also
    reads IFeature.IsSuppressed of every feature.
    """
    try:
        doc, err = sw_automation.get_active_doc()
        if err:
            return err

        from .automation.feature_index import tree_entries
        features = [{"name": entry.name, "type": entry.type or "<unknown>",
                     "suppressed": bool(entry.values["IsSuppressed"])}
                    for entry in tree_entries(sw_automation, doc, include_sub=False, members=("IsSuppressed",))]

        return {
            "success": True, "message": f"{len(features)} features found",
            "error_code": 0, "error_name": "swSuccess",
            "data": {"features": features, "count": len(features)}
        }
    except Exception as e:
        logger.error(f"List features error: {e}\n{traceback.format_exc()}")
        return {"success": False, "message": f"Error: {e}",
                "error_code": 999, "error_name": "swUnknownError", "data": {}}


# ============================================================================
# Sketch handlers
# ============================================================================

def _close_sketch_handler() -> Dict:
    """Close the active sketch if one is open."""
    try:
        doc, err = sw_automation.get_active_doc()
        if err:
            return err

        had_active = False
        try:
            had_active = doc.SketchManager.ActiveSketch is not None
        except Exception:
            pass

        if had_active:
            try:
                doc.SketchManager.InsertSketch(True)
            except Exception:
                try:
                    doc.InsertSketch2(True)
                except Exception:
                    pass
            return {"success": True, "message": "Sketch closed successfully",
                    "error_code": 0, "error_name": "swSuccess",
                    "data": {"had_active_sketch": True, "action": "closed"}}
        return {"success": True, "message": "No active sketch to close",
                "error_code": 0, "error_name": "swSuccess",
                "data": {"had_active_sketch": False, "action": "none"}}
    except Exception as e:
        logger.error(f"Close sketch error: {e}\n{traceback.format_exc()}")
        return {"success": False, "message": f"Error: {e}",
                "error_code": 999, "error_name": "swUnknownError",
                "data": {"traceback": traceback.format_exc()}}


def _get_sketch_status_handler() -> Dict:
    """Diagnostic info about the current sketch state."""
    try:
        doc, err = sw_automation.get_active_doc()
        if err:
            return err

        info = {"has_active_sketch": False, "active_sketch_name": None,
                "sketch_count": 0, "sketch_names": [], "feature_count": 0,
                "extrusion_count": 0}

        try:
            active_sketch = doc.SketchManager.ActiveSketch
            if active_sketch is not None:
                info["has_active_sketch"] = True
                info["active_sketch_name"] = com_get(active_sketch, "Name",
                                                     default="<unknown>")
        except Exception:
            pass

        from .automation.feature_index import tree_entries
        for entry in tree_entries(sw_automation, doc, include_sub=False):
            info["feature_count"] += 1
            if entry.type == "ProfileFeature":
                info["sketch_count"] += 1
                info["sketch_names"].append(entry.name)
            elif entry.type == "Extrusion":
                info["extrusion_count"] += 1

        status = "OPEN" if info["has_active_sketch"] else "CLOSED"
        msg = (f"Sketch status: {status}. "
               f"Sketches: {info['sketch_count']} {info['sketch_names']}. "
               f"Extrusions: {info['extrusion_count']}. "
               f"Total features: {info['feature_count']}")

        return {"success": True, "message": msg, "error_code": 0,
                "error_name": "swSuccess", "data": info}
    except Exception as e:
        logger.error(f"Sketch status error: {e}\n{traceback.format_exc()}")
        return {"success": False, "message": f"Error: {e}",
                "error_code": 999, "error_name": "swUnknownError",
                "data": {"traceback": traceback.format_exc()}}


def _fix_freeze_bar_handler() -> Dict:
    """Manually disable & top-move the Freeze Bar."""
    try:
        if not sw_automation.is_connected:
            r = sw_automation.connect()
            if not r["success"]:
                return r
        info = sw_automation.ensure_features_not_frozen()
        return {"success": True,
                "message": f"Freeze bar handled: {info}",
                "error_code": 0, "error_name": "swSuccess", "data": info}
    except Exception as e:
        logger.error(f"Fix freeze bar error: {e}\n{traceback.format_exc()}")
        return {"success": False, "message": f"Error: {e}",
                "error_code": 999, "error_name": "swUnknownError", "data": {}}


def _get_environment_status() -> Dict:
    """Environment diagnostics: connection, doc, typed module, freeze, modal."""
    data = {
        "connected": False, "active_document": None,
        "typed_module_available": False, "modeler_available": False,
        "freeze_bar": None, "modal_dialog": None, "ui_state": None,
        "session_metrics": None,
    }
    try:
        data["connected"] = sw_automation.is_connected
        if not data["connected"]:
            r = sw_automation.connect()
            data["connected"] = r["success"]

        if data["connected"]:
            doc = sw_automation.app.ActiveDoc
            if doc is not None:
                data["active_document"] = com_get(doc, "GetTitle",
                                                  default="<unknown>")
            data["typed_module_available"] = get_typed_module() is not None
            data["modeler_available"] = get_modeler(sw_automation.app) is not None
            data["modal_dialog"] = detect_modal_dialog()
            data["ui_state"] = data["modal_dialog"].get("state")
            data["session_metrics"] = sw_automation._runtime.report()
            try:
                data["freeze_bar"] = sw_automation.ensure_features_not_frozen(doc)
            except Exception:
                pass

        return {"success": data["connected"],
                "message": "Environment status",
                "error_code": 0 if data["connected"] else 100,
                "error_name": "swSuccess" if data["connected"] else "swConnectionError",
                "data": data}
    except Exception as e:
        logger.error(f"Env status error: {e}\n{traceback.format_exc()}")
        return {"success": False, "message": f"Error: {e}",
                "error_code": 999, "error_name": "swUnknownError", "data": data}


# ============================================================================
# Main Entry Point
# ============================================================================

async def main():
    """Main entry point for MCP server"""
    # Load native image-verification extensions before any worker/COM dispatch.
    # On Windows, first scipy.special initialization on the STA stalled inside
    # DLL loading while the transport was starting its response worker thread
    # (the read of the client's pipe: output_router.protocol_input).
    import importlib
    for dependency in ("numpy", "cv2", "scipy.ndimage"):
        importlib.import_module(dependency)
    logger.info("Starting SolidworksMCP v%s...", __version__)
    logger.info(f"Log file: {LOG_FILE}")
    # R9: only the server's own process keeps the helper list of execute_python on disk.
    from .automation import python_scripts
    python_scripts.enable_persistence()
    # R10: SOLIDWORKS_MCP_TRACEMALLOC=1 lets server_memory name the lines that allocated the server's memory.
    from .automation.server_memory import start_tracing_from_environment
    start_tracing_from_environment()

    # 6.46.0rc53: stdout carries the protocol; whatever the process prints outside a script's capture goes to stderr.
    from .automation import output_router
    output_router.install(protocol=True)
    import anyio
    messages = output_router.protocol_input()
    async with stdio_server(stdin=anyio.wrap_file(messages) if messages is not None else None) as (read_stream, write_stream):
        # A client that gives up a call says why; from then on its calls wait less.
        await server.run(client_wait.Watched(read_stream, client_wait.OpenCalls()), write_stream,
                         server.create_initialization_options())


def run():
    """Run the server"""
    import asyncio
    asyncio.run(main())


if __name__ == "__main__":
    run()
