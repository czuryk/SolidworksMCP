"""Transactional execution, CAD plans, capabilities, and model graphs."""

from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import inspect
import json
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import pythoncom
import win32com.client

from ..constants import SwErrors, SwSaveAsOptions
from .. import __version__ as MCP_VERSION
from .com_utils import (close_name, com_get, detect_modal_dialog, get_typed_module,
                        out_i4, null_dispatch, read_scope)
from .runtime import atomic_json_write, default_state_dir


MAX_PLAN_OPERATIONS = 100


logger = logging.getLogger(__name__)


class TransactionOperations:
    """Mixin providing safe compound operations over one COM apartment."""

    # Explicit whitelist.  Raw Python and recursive transaction/plan calls are
    # intentionally absent.
    PLAN_OPERATIONS = {
        "save_document", "create_parametric_sketch", "add_dimensions_batch",
        "advanced_extrude", "advanced_cut", "revolve_boss", "shell",
        "fillet_edges", "chamfer_edges", "reference_plane", "reference_axis",
        "linear_pattern", "circular_pattern", "mirror_feature",
        "rename_feature", "rename_body", "delete_feature", "show_body",
        "hide_body", "set_body_color", "set_body_transparency",
        "export_file", "export_bundle", "create_revolved_body",
        "create_swept_member", "create_multibody_insert",
        "create_semantic_primitive", "image_to_sketch",
        "export_sketch_geometry", "render_sketch_svg",
        "compare_sketches", "compare_sketch_to_reference",
        "compare_body_silhouette_to_image", "check_clearance",
        "body_volume", "probe_rays", "probe_section",
        "rename_new_body", "verify_named_body", "validate_sweep_path",
        "validate_sweep_profile", "create_sweep_feature",
    }

    @staticmethod
    def _elapsed_budget_exceeded(started: float,
                                 budget: Optional[Dict[str, Any]]) -> bool:
        limit = float((budget or {}).get("max_elapsed_sec", 300))
        if limit < 0:
            raise ValueError("max_elapsed_sec must be non-negative")
        return time.monotonic() - started >= limit

    def _walk_features_tx(self, doc, keep=False):
        """[(name, type, feature)] of the top-level features, at most 10000 (feature_index.tree_entries); feature is
        the COM object only with keep (drop the list inside a read_scope), else None."""
        from .feature_index import tree_entries
        return [(entry.name, entry.type or "?", entry.feature)
                for entry in tree_entries(self, doc, include_sub=False, keep=keep)[:10000]]

    def _persist_reference(self, doc, obj):
        try:
            raw = doc.Extension.GetPersistReference3(obj)
            if raw:
                return base64.b64encode(bytes(raw)).decode("ascii")
        except Exception:
            pass
        return None

    def _transaction_snapshot(self, doc,
                              include_persistent_ids: bool = False) -> Dict[str, Any]:
        """Capture rollback state without risky per-object persistent-ID COM calls.

        Feature/body names are unique in the transaction layer and are sufficient
        to identify objects created by a plan. Persistent references remain
        opt-in for diagnostics only: GetPersistReference3 can block indefinitely
        on a dirty SW2026 document after an interrupted feature operation.
        """
        if include_persistent_ids:
            # The COM objects are kept for GetPersistReference3 and released inside the command scope.
            with read_scope(self):
                features = [{"index": index, "name": name, "type": kind,
                             "persistent_id": self._persist_reference(doc, feat)}
                            for index, (name, kind, feat) in enumerate(self._walk_features_tx(doc, keep=True))]
        else:
            features = [{"index": index, "name": name, "type": kind, "persistent_id": None}
                        for index, (name, kind, _) in enumerate(self._walk_features_tx(doc))]
        bodies = []
        try:
            for body in doc.GetBodies2(0, False) or []:
                bbox = com_get(body, "GetBodyBox", default=None)
                bodies.append({
                    "name": str(com_get(body, "Name", default="?")),
                    "bbox_m": list(bbox) if bbox else None,
                    "faces": len(com_get(body, "GetFaces", default=[]) or []),
                    "persistent_id": (self._persist_reference(doc, body)
                                      if include_persistent_ids else None),
                })
        except Exception:
            pass
        active_sketch = None
        try:
            sketch = doc.SketchManager.ActiveSketch
            if sketch is not None:
                sf = com_get(sketch, "GetFeature", default=None)
                active_sketch = com_get(sf, "Name", default="<active>")
        except Exception:
            pass
        path = self._get_doc_path(doc)
        return {
            "document": self._get_doc_title(doc), "path": path,
            "saved_mtime": os.path.getmtime(path) if path and os.path.exists(path)
            else None,
            "features": features, "bodies": bodies,
            "feature_count": len(features), "solid_body_count": len(bodies),
            "active_sketch": active_sketch,
            "captured_at": time.time(),
        }

    def _save_copy(self, doc, path: str) -> Dict[str, Any]:
        path = os.path.abspath(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            os.remove(path)
        errors, warnings = out_i4(), out_i4()
        ok = False
        try:
            ok = bool(doc.Extension.SaveAs(
                path, 0, int(SwSaveAsOptions.swSaveAsOptions_Copy),
                null_dispatch(), errors, warnings))
        except Exception:
            try:
                ok = bool(doc.SaveAs3(
                    path, 0, int(SwSaveAsOptions.swSaveAsOptions_Copy)))
            except Exception:
                ok = False
        exists = os.path.exists(path) and os.path.getsize(path) > 0
        return {"success": bool(exists and (ok or exists)), "path": path,
                "size_bytes": os.path.getsize(path) if exists else 0,
                "errors": errors.value, "warnings": warnings.value}

    @staticmethod
    def _sha256(path):
        if not path or not os.path.exists(path):
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    def _create_checkpoint(self, doc, transaction_name: str,
                           checkpoint: Optional[Dict[str, Any]],
                           snapshot: Dict[str, Any], arguments=None):
        checkpoint = checkpoint or {}
        if checkpoint.get("mode") == "none":
            return {"success": True, "path": None, "manifest": None}
        path = checkpoint.get("path")
        if not path:
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", transaction_name)
            path = str(default_state_dir() / "checkpoints" /
                       f"{uuid.uuid4().hex}_{safe_name}.SLDPRT")
        source_path = snapshot.get('path')
        if os.path.exists(path):
            return {'success':False,'path':path,'error':'Checkpoint path already exists'}
        if source_path and os.path.isfile(source_path) and not bool(com_get(doc,'GetSaveFlag')):
            Path(path).parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source_path,path)
            saved = {'success':True,'path':str(Path(path).resolve()),
                     'size_bytes':os.path.getsize(path),'method':'saved_native_bytes'}
        else:
            saved = self._save_copy(doc, path)
        if not saved["success"]:
            return saved
        saved['sha256'] = self._sha256(saved['path'])
        try:
            sw_version = str(com_get(self._sw_app, "RevisionNumber",
                                     default="unknown"))
        except Exception:
            sw_version = "unknown"
        manifest = {
            "schema": "solidworks-mcp/checkpoint/v1",
            "transaction": transaction_name,
            "checkpoint": saved,
            "source": {"path": snapshot.get("path"),
                       "sha256": self._sha256(snapshot.get("path"))},
            "solidworks_version": sw_version, "mcp_version": MCP_VERSION,
            "unit": self._units.default_unit.value,
            "features": snapshot["features"], "bodies": snapshot["bodies"],
            "arguments": arguments or {}, "created_at": time.time(),
        }
        manifest_path = saved["path"] + ".manifest.json"
        atomic_json_write(manifest_path, manifest)
        saved["manifest"] = manifest_path
        keep_last = max(1, int(checkpoint.get(
            "keep_last_n", getattr(self._config, "keep_last_n_checkpoints", 10))))
        directory = Path(saved["path"]).parent
        # Retention owns only explicit checkpoint manifests. Never delete
        # arbitrary CAD files merely because the user selected their directory.
        owned = []
        for candidate in directory.glob('*.SLDPRT'):
            try:
                metadata=json.loads(Path(str(candidate)+'.manifest.json').read_text(encoding='utf-8'))
                if (metadata.get('schema') == 'solidworks-mcp/checkpoint/v1' and
                        Path(metadata['checkpoint']['path']).resolve() == candidate.resolve() and
                        candidate.resolve() != Path(source_path or '').resolve()):
                    owned.append(candidate)
            except (OSError,ValueError,KeyError):
                pass
        # The checkpoint just written is always the newest: file times alone tie when two
        # checkpoints are made within one clock tick, and the tie could delete the wrong one.
        current = Path(saved["path"]).resolve()
        checkpoints = sorted(owned,
                             key=lambda item: (item.resolve() == current, item.stat().st_mtime_ns),
                             reverse=True)
        removed = []
        for old in checkpoints[keep_last:]:
            try:
                old.unlink()
                sidecar = Path(str(old) + ".manifest.json")
                if sidecar.exists():
                    sidecar.unlink()
                removed.append(str(old))
            except OSError:
                pass
        saved["retention_removed"] = removed
        self._runtime.last_checkpoint_at = time.time()
        self._runtime.increment("checkpoints_created")
        return saved

    def _delete_created_features(self, doc, before, after):
        old_ids = {f.get("persistent_id") for f in before["features"]
                   if f.get("persistent_id")}
        old_names = {f["name"] for f in before["features"]}
        created = [f for f in after["features"] if
                   ((f.get("persistent_id") and f["persistent_id"] not in old_ids)
                    or (not f.get("persistent_id") and f["name"] not in old_names))]
        deleted = []
        failed = []
        for item in reversed(created):
            result = self.delete_feature(item["name"], delete_absorbed=True)
            if result.get("success"):
                deleted.append(item["name"])
            else:
                failed.append(item["name"])
        return deleted, failed

    @staticmethod
    def _snapshots_equivalent(left, right):
        return ({f["name"] for f in left["features"]} ==
                {f["name"] for f in right["features"]} and
                {b["name"] for b in left["bodies"]} ==
                {b["name"] for b in right["bodies"]} and
                left["solid_body_count"] == right["solid_body_count"])

    def _rollback_transaction(self, doc, before, checkpoint_path):
        restored=False
        current=None
        error=None
        try:
            if not checkpoint_path or not before.get('path'):
                raise RuntimeError('No saved native checkpoint is available; restoration is unproven')
            source=Path(before['path']).resolve()
            checkpoint=Path(checkpoint_path).resolve()
            metadata=json.loads(Path(str(checkpoint)+'.manifest.json').read_text(encoding='utf-8'))
            if (metadata.get('schema') != 'solidworks-mcp/checkpoint/v1' or
                    Path(metadata['source']['path']).resolve() != source or
                    Path(metadata['checkpoint']['path']).resolve() != checkpoint or
                    checkpoint == source or
                    self._sha256(checkpoint) != metadata['checkpoint'].get('sha256') or
                    self._sha256(checkpoint) != metadata['source'].get('sha256')):
                raise RuntimeError('Checkpoint identity or saved native bytes did not verify')
            active=self._sw_app.ActiveDoc
            if active is None or Path(self._get_doc_path(active)).resolve() != source:
                raise RuntimeError('Active document changed; automatic rollback will not touch another document')
            self._sw_app.CloseDoc(close_name(doc))
            shutil.copyfile(checkpoint,source)
            opened=self.open_document(str(source))
            active=self._sw_app.ActiveDoc
            restored=bool(opened.get('success') and active is not None and
                          Path(self._get_doc_path(active)).resolve() == source and
                          self._sha256(source) == metadata['source']['sha256'])
            if restored:
                current=self._transaction_snapshot(active)
        except Exception as exc:
            error=str(exc)
        self._runtime.increment('rollbacks')
        return {'rolled_back':restored,'document_restored':restored,
                'method':'verified_native_file_restore','checkpoint_reopened':restored,
                'fallback_error':error,'current':current}

    def _call_operation(self, name: str, args: Dict[str, Any]) -> Dict:
        if name not in self.PLAN_OPERATIONS:
            return self._error(
                "INVALID_PLAN", f"Operation '{name}' is not whitelisted",
                recommended_actions=[
                    "Use a supported native CAD operation; arbitrary logic "
                    "belongs in execute_python outside a CAD plan."])
        args = dict(args or {})
        for common in ("budget", "idempotency_key", "allow_unsaved_document",
                       "save_path", "ui_guard"):
            args.pop(common, None)
        if name == "show_body":
            return self.set_body_visibility(args.get("name", ""), True)
        if name == "hide_body":
            return self.set_body_visibility(args.get("name", ""), False)
        method = getattr(self, name, None)
        if method is None:
            return self._error("CAPABILITY_UNAVAILABLE",
                               f"Operation '{name}' is unavailable")
        try:
            signature = inspect.signature(method)
            accepted = {k: v for k, v in args.items()
                        if k in signature.parameters}
            return method(**accepted)
        except Exception as exc:
            hresult = getattr(exc, "hresult", None)
            return self._error(
                "COM_MEMBER_MISMATCH", f"{name} failed: {exc}",
                com_hresult=hresult, recoverable=True,
                recommended_actions=[
                    "Inspect capabilities and the structured COM details; do "
                    "not retry more than once without changing the strategy."])

    @staticmethod
    def _resolve_step_refs(value, steps):
        if isinstance(value, str) and value.startswith("$steps."):
            parts = value.split(".")[1:]
            current = steps
            for part in parts:
                current = current[int(part)] if isinstance(current, list) else current[part]
            return current
        if isinstance(value, list):
            return [TransactionOperations._resolve_step_refs(v, steps)
                    for v in value]
        if isinstance(value, dict):
            return {k: TransactionOperations._resolve_step_refs(v, steps)
                    for k, v in value.items()}
        return value

    def _condition_matches(self, condition, steps):
        if not condition:
            return True
        if set(condition) - {"step_success", "body_exists", "feature_exists"}:
            raise ValueError("Unsafe/unknown plan condition")
        if "step_success" in condition:
            index = int(condition["step_success"])
            if index >= len(steps) or not steps[index].get("success"):
                return False
        doc, err = self.get_active_doc()
        if err:
            return False
        snapshot = self._transaction_snapshot(doc)
        if "body_exists" in condition and condition["body_exists"] not in {
                b["name"] for b in snapshot["bodies"]}:
            return False
        if "feature_exists" in condition and condition["feature_exists"] not in {
                f["name"] for f in snapshot["features"]}:
            return False
        return True

    def _validate_invariants(self, invariants, before, after, step_results):
        invariants = invariants or {}
        failures = []
        feature_names = {f["name"] for f in after["features"]}
        before_features = {f["name"] for f in before["features"]}
        body_names = {b["name"] for b in after["bodies"]}
        for name in invariants.get("expected_new_features", []):
            if name not in feature_names or name in before_features:
                failures.append(f"expected new feature '{name}'")
        for name in invariants.get("required_bodies", []):
            if name not in body_names:
                failures.append(f"required body '{name}'")
        expected_bodies = invariants.get("solid_body_count")
        count = after["solid_body_count"]
        if isinstance(expected_bodies, int) and count != expected_bodies:
            failures.append(f"solid_body_count={count}, expected {expected_bodies}")
        elif isinstance(expected_bodies, dict):
            if count < expected_bodies.get("min", count):
                failures.append("solid body count below minimum")
            if count > expected_bodies.get("max", count):
                failures.append("solid body count above maximum")
        for path in invariants.get("required_files", []):
            if not os.path.exists(path) or os.path.getsize(path) <= 0:
                failures.append(f"required file missing/empty: {path}")
        if invariants.get("no_modal_dialog", True) and detect_modal_dialog().get("modal"):
            failures.append("SolidWorks UI is blocked by a modal dialog")
        for sketch_name, expected in invariants.get("sketch_status", {}).items():
            status = self.analyze_sketch_dof(sketch_name,
                                             include_recommendations=False)
            actual = (status.get("data") or {}).get("status")
            if actual != expected:
                failures.append(
                    f"sketch '{sketch_name}' status={actual}, expected={expected}")
        return failures

    def run_transaction(self, name: str, operations: List[Dict[str, Any]],
                        checkpoint: Dict[str, Any] = None,
                        invariants: Dict[str, Any] = None,
                        on_failure: str = "rollback",
                        idempotency_key: str = None,
                        save_policy: Dict[str, Any] = None,
                        budget: Dict[str, Any] = None,
                        allow_unsaved_document: bool = False,
                        save_path: str = None) -> Dict:
        if not name:
            return self._error("INVALID_PLAN", "Transaction name is required")
        if not isinstance(operations, list) or len(operations) > MAX_PLAN_OPERATIONS:
            return self._error(
                "INVALID_PLAN",
                f"operations must be a list with at most {MAX_PLAN_OPERATIONS} items")
        doc, err = self.get_active_doc()
        if err:
            return err
        if not self._get_doc_path(doc):
            if save_path:
                saved = self.save_document(save_path)
                if not saved.get("success"):
                    return saved
                doc, _ = self.get_active_doc()
            elif not allow_unsaved_document:
                return self._error(
                    "DOCUMENT_UNSAVED",
                    "Compound mutation requires save_path or explicit "
                    "allow_unsaved_document=true",
                    recommended_actions=["Provide an absolute .SLDPRT save_path."])
        save_policy = save_policy or {}
        if save_policy.get("save_before"):
            save_before_result = self.save_document()
            if not save_before_result.get("success"):
                return save_before_result
        if on_failure == 'rollback' and bool(com_get(doc, 'GetSaveFlag')):
            return self._error('DOCUMENT_DIRTY',
                'Save manual changes before a transaction that promises native file rollback')
        logger.info("Transaction name=%s stage=snapshot_before begin", name)
        before = self._transaction_snapshot(doc)
        logger.info(
            "Transaction name=%s stage=snapshot_before complete features=%s bodies=%s",
            name, before["feature_count"], before["solid_body_count"])
        tx_id = uuid.uuid4().hex
        self._runtime.active_transaction_id = tx_id
        effective_checkpoint = checkpoint
        if save_policy.get("save_checkpoint") is False:
            effective_checkpoint = {"mode": "none"}
        elif save_policy.get("keep_last_n_checkpoints") is not None:
            effective_checkpoint = dict(checkpoint or {})
            effective_checkpoint["keep_last_n"] = save_policy[
                "keep_last_n_checkpoints"]
        logger.info("Transaction id=%s name=%s stage=checkpoint begin mode=%s",
                    tx_id, name, (effective_checkpoint or {}).get("mode"))
        checkpoint_result = self._create_checkpoint(
            doc, name, effective_checkpoint, before,
            {"operations": operations, "invariants": invariants})
        logger.info(
            "Transaction id=%s name=%s stage=checkpoint complete success=%s path=%s",
            tx_id, name, bool(checkpoint_result.get("success")),
            checkpoint_result.get("path"))
        if not checkpoint_result.get("success"):
            self._runtime.active_transaction_id = None
            return self._error(
                "TRANSACTION_ROLLBACK_FAILED",
                "Could not create the required checkpoint",
                recoverable=False, details=checkpoint_result)
        steps = []
        started = time.monotonic()
        failure = None
        logger.info("Transaction id=%s name=%s stage=execute begin steps=%s",
                    tx_id, name, len(operations))
        try:
            for index, operation in enumerate(operations):
                if self._elapsed_budget_exceeded(started, budget):
                    self._runtime.increment("budget_exceeded")
                    failure = self._error(
                        "BUDGET_EXCEEDED", "Transaction elapsed-time budget exceeded",
                        details={"step": index})
                    break
                active=self._sw_app.ActiveDoc
                if (active is None or self._get_doc_path(active) != before.get('path')):
                    failure=self._error('DOCUMENT_MISMATCH', 'Active document changed during transaction')
                    break
                if not isinstance(operation, dict) or "op" not in operation:
                    failure = self._error("INVALID_PLAN",
                                          f"Invalid operation at index {index}")
                    break
                if not self._condition_matches(operation.get("when"), steps):
                    steps.append({"success": True, "skipped": True,
                                  "message": "condition did not match"})
                    continue
                args = self._resolve_step_refs(operation.get("args", {}), steps)
                step_started = time.monotonic()
                logger.info(
                    "Transaction id=%s name=%s step=%s op=%s stage=begin",
                    tx_id, name, index, operation["op"])
                step = self._call_operation(operation["op"], args)
                logger.info(
                    "Transaction id=%s name=%s step=%s op=%s "
                    "stage=complete success=%s elapsed_ms=%.3f",
                    tx_id, name, index, operation["op"],
                    bool(step.get("success")),
                    (time.monotonic() - step_started) * 1000.0)
                step.setdefault("data", {})["step_index"] = index
                step["data"]["operation"] = operation["op"]
                steps.append(step)
                active=self._sw_app.ActiveDoc
                if (active is None or self._get_doc_path(active) != before.get('path')):
                    failure=self._error('DOCUMENT_MISMATCH', 'Active document changed during transaction')
                    break
                if not step.get("success") and not operation.get(
                        "continue_on_failure", False):
                    failure = step
                    break
            logger.info("Transaction id=%s name=%s stage=snapshot_after begin",
                        tx_id, name)
            after = self._transaction_snapshot(doc)
            logger.info("Transaction id=%s name=%s stage=snapshot_after complete",
                        tx_id, name)
            invariant_failures = [] if failure else self._validate_invariants(
                invariants, before, after, steps)
            if invariant_failures:
                failure = self._error(
                    "INVARIANT_FAILED", "Transaction invariant failed",
                    details={"failures": invariant_failures})
            if failure:
                rollback = ({"rolled_back": False, "document_restored": False}
                            if on_failure != "rollback" else
                            self._rollback_transaction(
                                doc, before, checkpoint_result.get("path")))
                code = ((failure.get("data") or {}).get("error") or {}).get(
                    "code", "INVARIANT_FAILED")
                result = self._error(
                    code, f"Transaction '{name}' failed",
                    document_restored=rollback.get("document_restored"),
                    details={"transaction_id": tx_id, "committed": False,
                             "rolled_back": rollback.get("rolled_back"),
                             "checkpoint": checkpoint_result,
                             "changed_objects": self._diff_snapshots(before, after),
                             "steps": steps, "cause": failure,
                             "rollback": rollback})
                return result
            save_result = None
            if save_policy.get("save_after_success", True):
                save_result = self.save_document()
                if not save_result.get("success"):
                    return self._error('TRANSACTION_SAVE_FAILED',
                        'Geometry was executed but the native save failed',
                        details={'transaction_id':tx_id, 'committed':False,
                                 'geometry_changed':True, 'save_result':save_result,
                                 'checkpoint':checkpoint_result, 'steps':steps})
                if save_result.get("success"):
                    self._runtime.increment("files_saved")
                    if after["solid_body_count"]:
                        self._runtime.last_saved_body_at = time.time()
            result = self._result(
                True, f"Transaction '{name}' committed", SwErrors.swSuccess,
                {"transaction_id": tx_id, "committed": True,
                 "rolled_back": False, "checkpoint": checkpoint_result,
                 "changed_objects": self._diff_snapshots(before, after),
                 "steps": steps, "invariants": "passed",
                 "save_result": save_result,
                 "elapsed_ms": round((time.monotonic() - started) * 1000, 3)})
            logger.info("Transaction id=%s name=%s stage=committed", tx_id, name)
            return result
        except Exception as exc:
            after = self._transaction_snapshot(doc)
            rollback = self._rollback_transaction(
                doc, before, checkpoint_result.get("path"))
            return self._error(
                "COM_MEMBER_MISMATCH", f"Transaction '{name}' crashed: {exc}",
                com_hresult=getattr(exc, "hresult", None),
                document_restored=rollback.get("document_restored"),
                details={"transaction_id": tx_id, "committed": False,
                         "rolled_back": rollback.get("rolled_back"),
                         "checkpoint": checkpoint_result, "steps": steps,
                         "rollback": rollback})
        finally:
            self._runtime.active_transaction_id = None

    @staticmethod
    def _diff_snapshots(before, after):
        bf, af = {f["name"] for f in before["features"]}, {
            f["name"] for f in after["features"]}
        bb, ab = {b["name"] for b in before["bodies"]}, {
            b["name"] for b in after["bodies"]}
        return {"features_created": sorted(af - bf),
                "features_deleted": sorted(bf - af),
                "bodies_created": sorted(ab - bb),
                "bodies_deleted": sorted(bb - ab)}

    def execute_cad_plan(self, plan_id: str, operations: List[Dict[str, Any]],
                         transaction: Dict[str, Any] = None,
                         invariants: Dict[str, Any] = None,
                         unit: str = None, budget: Dict[str, Any] = None,
                         allow_unsaved_document: bool = False,
                         save_path: str = None) -> Dict:
        if unit:
            for operation in operations or []:
                operation.setdefault("args", {}).setdefault("unit", unit)
        transaction = transaction or {}
        return self.run_transaction(
            name=plan_id, operations=operations,
            checkpoint={"mode": "save_copy"} if transaction.get(
                "checkpoint_before", True) else {"mode": "none"},
            invariants=invariants,
            on_failure="rollback" if transaction.get(
                "rollback_on_failure", True) else "leave_partial",
            idempotency_key=plan_id, budget=budget,
            allow_unsaved_document=allow_unsaved_document,
            save_path=save_path)

    def get_session_metrics(self) -> Dict:
        return self._result(True, "Session metrics", SwErrors.swSuccess,
                            self._runtime.report())

    def get_capabilities(self) -> Dict:
        modules = {name: importlib.util.find_spec(name) is not None for name in
                   ("cv2", "numpy", "scipy", "skimage", "PIL", "shapely")}
        version = "not connected"
        if self._sw_app is not None:
            version = str(com_get(self._sw_app, "RevisionNumber",
                                  default="unknown"))
        limitations = [
            "Perspective images require explicit homography or trace_as_is.",
            "Region matting supports silhouette modes; stroke_centerlines, "
            "stroke_edges, and all_visible_edges require the separate line-art backend.",
            "Existing sweep paths/profiles must be named sketches and require "
            "SOLIDWORKS read-back. Newly declared paths are validated before "
            "COM. On SW2026 circular members use a materialized circle sketch; "
            "the special circular-profile API is disabled because it can block COM.",
            "Persistent IDs can become invalid after topology-changing rebuilds.",
            "Unknown modal dialogs are never auto-confirmed.",
            "Autotrace and Picture to Sketch are interactive PropertyManager "
            "features and expose no public API entry point.",
            "Equation B-splines above the per-entity control-point cap are "
            "rejected before COM because SW2026 import cost grows nonlinearly.",
            "SW2026 curve-parameter and tessellation read-back can block for "
            "minutes on dense fit-splines; construction-reference image "
            "commits therefore batch explicit NURBS per loop and use bounded "
            "metadata/endpoint read-back.",
        ]
        try:
            from .deep_vectorization import capability_report
            deep_vectorization = capability_report()
        except Exception as exc:
            deep_vectorization = {"available": False, "error": str(exc)}
        return self._result(True, "Capabilities", SwErrors.swSuccess, {
            "solidworks_version": version, "mcp_version": MCP_VERSION,
            "typed_interfaces": get_typed_module() is not None,
            "operations": sorted(self.PLAN_OPERATIONS | {
                "run_transaction", "execute_cad_plan", "analyze_sketch_dof",
                "get_session_metrics", "get_capabilities", "sync_model_graph",
                "get_model_context", "model_api_lookup", "execute_model_code",
                "observe_model", "measure_reference", "inspect_model", "export_model"}),
            "shape_program": {
                "version": 3, "modes": ["analyze", "create", "edit"],
                "constructors": ["sectioned_solid", "tube", "variable_tube", "dome", "revolve",
                                 "ellipsoid", "rounded_prism", "combine", "mirror", "surface_patch", "surface_panel",
                                 "frame", "place", "anchored_extrude", "plane", "outline", "curve", "surface_curve",
                                 "face", "extrude", "boundary_surface", "loft_surface", "planar_surface",
                                 "offset_surface", "knit", "thicken", "cut_with_surface", "split_region",
                                 "trim_sheet", "recess", "inlay", "raised_strip", "facet", "groove", "sweep", "torus",
                                 "scale"],
                "anchors": ["surface_point_declared_family", "path_point", "path_tangent", "face_anchor_native_ray_intersection"],
                "surface_patch": "native_offset_thicken_clipped_by_explicit_mask; host preserved",
                "boolean_operations": ["union", "difference", "intersection"],
                "body_pairs": "native minimum distance and temporary intersection; tri-state acceptance",
                "ellipsoid_aspect": "exact_constant_ratio_or_explicit_guided_approximation",
                "coordinate_system": {"unit": "mm", "up": "Y", "width": "X", "depth": "Z"},
                "native_parameter_bindings": True, "in_place_edit": True,
                "edit_scope": "dependency_reconcile", "embedded_native_record": True,
                "parameter_growth": True, "legacy_v2_edit_scope": "same_topology",
                "native_curve_conditioning": "15_significant_digit_constants; polynomial_Horner; one_exact_path_reversal_on_native_warning; retained_for_edits",
                "inline_images": True,
                "observation": "document_revision_guard; scoped_components; shared_native_scale; camera_restore; native_mass_and_surfaces; optional_body_scoped_radial_sections; restoring_command_scope",
                "reference_measurements": "COM_free_targeted_raster_extents; optional; no_CAD_entities",
                "tool_surface": "compact_12_default; expert_tools_gateway; optional_expert_profile",
                "inspection": "revision_bound_native_facts; optional_exact_extrema_and_Check3; no_CAD_entities",
                "delivery": "new_directory_native_STEP_per_body_STL; saved_source_preserved; kernel_units_topology_volume_checks",
                "delivery_unverified": ["likeness", "native_parameter_cycle", "manufacturing_clearances",
                                        "wall_thickness", "mesh_self_intersections", "unity_rig"],
                "raw_python_ui_watchdog": "isolated_UI_only_monitor; shared_STA; active_com_get_cause; scoped_dimension_modify_only",
                "execution": "serial_STA_owner; all_CAD_calls_leased; caller_deadline_not_COM_cancel; durable_quarantine; explicit_reconciliation; durable_document_revision_payload_receipts",
            },
            "geometry_backend": {"shapely": modules["shapely"],
                                 "scipy": modules["scipy"]},
            "image_backend": modules,
            "deep_vectorization": deep_vectorization,
            "vectorization_controls": {
                "projection_modes": [
                    "orthographic", "homography", "trace_as_is"],
                "output_modes": [
                    "locked_trace", "minimal_parametric",
                    "reference_spline", "construction_reference"],
                "homography_requires_ordered_source_quad": True,
                "post_com_reverse_raster_required": True,
                "default_max_control_points_per_spline": 64,
                "cad_cost_model": "batched_composite_nurbs_with_bounded_readback",
                "closed_silhouette_fallback": "curvature_split_bounded_nurbs",
                "lineart_consensus": "mutual_probability_band_support",
            },
            "body_silhouette_comparison": {
                "default_candidate_source": "native_mesh",
                "candidate_sources": ["native_mesh",
                                      "screenshot_segmentation"],
                "native_mesh_projection": "selected_body_stl_triangle_union",
                "viewport_role": "independent_visual_evidence",
                "requires_explicit_metric_transform": True,
                "native_capture_boundary": "leased_isolated_client; killed_client_quarantines_native_session",
                "cancellation_propagated": True,
                "diagnostic_suffix": ".body-comparison-diagnostic.json",
            },
            "scoped_cut_bbox": {
                "affected_region": "newly_affected_region_bbox",
                "connected_faces": "connected_result_face_bbox",
                "expected_bbox_prefers_affected_region": True,
            },
            "export_bundle_progress": {
                "stage_events": True,
                "comparable_four_body_budget_sec": 360,
            },
            "request_idempotency": {
                "boundary": "public_MCP_mutations_for_saved_parts",
                "shape_default": "automatic_deterministic_key",
                "legacy": "explicit_key_or_plan_id_requires_document_path_and_expected_revision",
                "storage": "LOCALAPPDATA/SolidworksMCP/request-receipts.sqlite3",
                "replay": "historical_result_only_if_saved_native_state_matches; no_old_images",
                "unknown": "never_automatically_reexecuted",
                "lookup": "get_request_status_COM_free",
            },
            "max_plan_operations": MAX_PLAN_OPERATIONS,
            "export_formats": ["sldprt", "step", "stp", "stl", "iges",
                               "x_t", "x_b", "3mf", "sat", "wrl", "ply"],
            "known_limitations": limitations,
        })

    def recover_environment(self, retry_operation: Dict[str, Any] = None,
                            max_retries: int = 1,
                            dialog_policy: Dict[str, str] = None) -> Dict:
        max_retries = max(0, min(int(max_retries), 1))
        policy = dict(dialog_policy or {})
        if any((key, value) != ("rebuild_error", "close") for key, value in policy.items()):
            return self._error(
                "INVALID_ARGUMENT",
                'dialog_policy accepts only {"rebuild_error": "close"}: other dialogs are '
                "answered in SolidWorks by a person")
        actions = []
        closed_dialogs = []
        ui = detect_modal_dialog()
        if ui.get("modal"):
            closed_dialogs, ui = self._close_rebuild_error_dialogs(ui, policy)
            if any(item.get("resolved") for item in closed_dialogs):
                actions.append("rebuild_error_dialog_closed")
        if ui.get("modal"):
            blocking = [d for d in ui.get("window_details", []) if d.get("blocking")]
            only_rebuild = bool(blocking) and all(d.get("classification") == "rebuild_error" for d in blocking)
            return self._error(
                "MODAL_DIALOG_BLOCKING",
                "Recovery stopped because a dialog is open"
                + (": What's Wrong closes with dialog_policy={\"rebuild_error\": \"close\"}"
                   if only_rebuild and not policy else
                   "; it must be answered in SolidWorks by a person" if not only_rebuild else ""),
                details={"ui": ui, "actions": actions,
                         **({"closed_dialogs": closed_dialogs} if closed_dialogs else {})})
        doc, err = self.get_active_doc()
        if err:
            return err
        try:
            doc.ClearSelection2(True)
            actions.append("selection_cleared")
        except Exception:
            pass
        try:
            if doc.SketchManager.ActiveSketch is not None:
                doc.SketchManager.InsertSketch(True)
                actions.append("sketch_edit_exited")
        except Exception:
            pass
        freeze = self.ensure_features_not_frozen(doc)
        actions.append("freeze_bar_checked")
        health = None
        closed_dialogs = [item for item in closed_dialogs if item.get("resolved")]
        if closed_dialogs:
            # What the closed dialog listed, read from the tree (A4).
            try:
                from .feature_health import feature_health, summary
                health = summary(feature_health(self, doc))
            except Exception as exc:
                logger.info("Feature health after the What's Wrong dialog unavailable: %s", exc)
        retried = None
        if retry_operation and max_retries:
            retried = self._call_operation(retry_operation.get("op", ""),
                                           retry_operation.get("args", {}))
        return self._result(True, "Environment recovery completed"
                            + (" (What's Wrong closed)" if closed_dialogs else ""),
                            SwErrors.swSuccess,
                            {"state": "UI_RECOVERED", "actions": actions,
                             "freeze_bar": freeze, "retry": retried,
                             **({"closed_dialogs": closed_dialogs} if closed_dialogs else {}),
                             **({"feature_health": health} if health else {})})

    def _close_rebuild_error_dialogs(self, ui, policy):
        """Close What's Wrong when it is all that blocks; (closed dialogs, UI state afterwards).

        Without a policy it is closed as the preflight of every call closes it (not with
        SOLIDWORKS_MCP_REBUILD_DIALOGS=1 or a disabled main frame); dialog_policy
        {"rebuild_error": "close"} closes it in those cases too. Any other blocking window
        leaves everything as it is: only a person answers an unknown dialog.
        """
        from .rebuild_dialogs import close_whats_wrong
        return close_whats_wrong(ui, automatic=policy.get("rebuild_error") != "close")

    def sync_model_graph(self, graph_id: str, nodes: List[Dict[str, Any]],
                         mode: str = "apply", invariants=None,
                         save_path: str = None,
                         allow_unsaved_document: bool = False) -> Dict:
        if mode not in {"plan", "apply"}:
            return self._error("INVALID_PLAN", "mode must be plan or apply")
        node_by_id = {}
        for node in nodes or []:
            node_id = node.get("id")
            if not node_id or node_id in node_by_id:
                return self._error("INVALID_PLAN", "Node IDs must be unique")
            node_by_id[node_id] = node
        visiting, visited, order = set(), set(), []

        def visit(node_id):
            if node_id in visiting:
                raise ValueError(f"Cycle detected at '{node_id}'")
            if node_id in visited:
                return
            if node_id not in node_by_id:
                raise ValueError(f"Unknown dependency '{node_id}'")
            visiting.add(node_id)
            for dep in node_by_id[node_id].get("depends_on", []):
                visit(dep)
            visiting.remove(node_id)
            visited.add(node_id)
            order.append(node_id)

        try:
            for node_id in node_by_id:
                visit(node_id)
        except ValueError as exc:
            return self._error("INVALID_PLAN", str(exc))
        doc, err = self.get_active_doc()
        if err:
            return err
        current = self._transaction_snapshot(doc)
        feature_names = {f["name"] for f in current["features"]}
        operations, diff = [], []
        previous = self._runtime.model_graphs.get(graph_id, {})
        for node_id in order:
            node = node_by_id[node_id]
            digest = hashlib.sha256(json.dumps(
                node, sort_keys=True, default=str).encode("utf-8")).hexdigest()
            expected = node.get("expected_feature")
            unchanged = previous.get(node_id) == digest and (
                not expected or expected in feature_names)
            action = "unchanged" if unchanged else "create_or_update"
            diff.append({"id": node_id, "action": action,
                         "expected_feature": expected})
            if not unchanged:
                operations.append({"op": node.get("op"),
                                   "args": node.get("args", {})})
        if mode == "plan":
            return self._result(True, "Model graph diff", SwErrors.swSuccess,
                                {"graph_id": graph_id, "order": order,
                                 "diff": diff, "operations": operations})
        desired_digest = hashlib.sha256(json.dumps(
            {node_id: node_by_id[node_id] for node_id in order},
            sort_keys=True, default=str).encode("utf-8")).hexdigest()
        result = self.execute_cad_plan(
            f"model_graph:{graph_id}:{desired_digest[:16]}", operations,
            transaction={"checkpoint_before": True,
                         "rollback_on_failure": True},
            invariants=invariants, save_path=save_path,
            allow_unsaved_document=allow_unsaved_document)
        if result.get("success"):
            self._runtime.model_graphs[graph_id] = {
                node_id: hashlib.sha256(json.dumps(
                    node_by_id[node_id], sort_keys=True, default=str
                ).encode("utf-8")).hexdigest() for node_id in order}
            result.setdefault("data", {})["graph_diff"] = diff
            result["data"]["desired_graph_sha256"] = desired_digest
        return result
