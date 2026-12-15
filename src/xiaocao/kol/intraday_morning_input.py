"""Build a private, authority-zero intraday model input from a live snapshot.

The adapter is deliberately outside the deterministic protective monitor.  It
may run only after the existing Paper and APP checkpoints and never publishes a
policy, writes a trading ledger, or calls a model itself.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .morning_snapshot import (
    DEFAULT_ROOT,
    decision_input_fingerprint,
    read_current_live,
    validate_live_decision_input,
)


_APP_TERMINAL_OR_EXACT_UNRESOLVED = {
    "blocked", "executed", "no_action", "observed", "pending", "settled",
}
_RUN_CLOCK_RE = re.compile(r"(\d{8}T\d{12}[+-]\d{4})")


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False, default=str,
    ).encode("utf-8")


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _checkpoint(path: Path | None, *, label: str) -> dict[str, Any]:
    if path is None:
        return {"status": "not_attached", "label": label}
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError(f"{label.upper()}_CHECKPOINT_REGULAR_FILE_REQUIRED")
    raw = candidate.read_bytes()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label.upper()}_CHECKPOINT_JSON_INVALID") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label.upper()}_CHECKPOINT_OBJECT_REQUIRED")
    run_id = value.get("run_id")
    match = _RUN_CLOCK_RE.search(run_id) if isinstance(run_id, str) else None
    run_observed_at = (
        datetime.strptime(match.group(1), "%Y%m%dT%H%M%S%f%z").isoformat()
        if match is not None else None
    )
    return {
        "status": "attached",
        "label": label,
        "path": str(candidate.resolve()),
        "file_sha256": hashlib.sha256(raw).hexdigest(),
        "trade_date": value.get("trade_date") or value.get("date"),
        "phase": value.get("phase"),
        "checkpoint_status": value.get("status"),
        "run_id": run_id,
        "run_observed_at": run_observed_at,
        "automation_identity": value.get("automation_identity"),
        "reason": value.get("reason"),
        "account": value.get("account"),
        "risk_receipt": value.get("risk_receipt"),
        "decisions": value.get("decisions", []),
        "deferred_buy_plan_ids": value.get("deferred_buy_plan_ids", []),
        "deferred_monitor_lots": value.get("deferred_monitor_lots", []),
        "execution_receipts": value.get("execution_receipts", []),
        "reconciliation_receipts": value.get("reconciliation_receipts", []),
    }


def _validate_app_checkpoint(
    checkpoint: dict[str, Any], *, trade_date: str, phase: str,
    as_of: datetime, expected_identity: dict[str, Any],
    paper_completed_at: datetime, expected_run_id: str,
    expected_file_sha256: str, max_age_seconds: int = 300,
) -> None:
    if checkpoint.get("status") != "attached":
        raise ValueError("PROTECTIVE_CHECKPOINTS_REQUIRED_BEFORE_MORNING_REVIEW")
    if checkpoint.get("trade_date") != trade_date:
        raise ValueError("APP_CHECKPOINT_DATE_MISMATCH")
    if checkpoint.get("phase") != phase:
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_PHASE_MISMATCH")
    if checkpoint.get("checkpoint_status") not in _APP_TERMINAL_OR_EXACT_UNRESOLVED:
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_TERMINAL_REQUIRED")
    run_id = checkpoint.get("run_id")
    if run_id != expected_run_id:
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_RUN_BINDING_INVALID")
    if checkpoint.get("file_sha256") != expected_file_sha256:
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_HASH_BINDING_INVALID")
    match = _RUN_CLOCK_RE.search(run_id) if isinstance(run_id, str) else None
    if match is None:
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_RUN_ID_REQUIRED")
    observed = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S%f%z")
    age = (as_of - observed.astimezone(as_of.tzinfo)).total_seconds()
    if age < 0 or age > max_age_seconds:
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_STALE")
    if observed < paper_completed_at.astimezone(observed.tzinfo):
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_PRECEDES_PAPER")
    identity = checkpoint.get("automation_identity")
    expected_automation = (
        "xiaocao-intraday-monitor" if phase == "opening"
        else "xiaocao-intraday-monitor-05"
    )
    if (
        not isinstance(identity, dict)
        or identity.get("automation_id") != expected_automation
        or identity.get("market_date") != trade_date
        or identity.get("thread_id") != expected_identity.get("thread_id")
        or identity.get("header_sha256") != expected_identity.get("header_sha256")
        or identity.get("identity_proof") != expected_identity.get("identity_proof")
        or not isinstance(identity.get("header_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", identity["header_sha256"])
        or not isinstance(identity.get("identity_proof"), str)
        or not identity["identity_proof"].strip()
    ):
        raise ValueError("APP_PROTECTIVE_CHECKPOINT_IDENTITY_MISMATCH")


def _aware_local(value: str, *, timezone) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone) if parsed.tzinfo is None else parsed


def write_paper_protective_receipt(
    *, repo_root: Path, trade_date: str, phase: str,
    automation_identity: dict[str, Any], started_at: datetime, completed_at: datetime,
    decision: dict[str, Any], risk_receipt: dict[str, Any],
    private_root: Path = DEFAULT_ROOT,
) -> Path:
    """Persist the producer-bound Paper terminal and its exact risk receipt."""
    expected_automation = (
        "xiaocao-intraday-monitor" if phase == "opening"
        else "xiaocao-intraday-monitor-05" if phase == "sparse" else None
    )
    automation_id = automation_identity.get("automation_id")
    thread_id = automation_identity.get("thread_id")
    if (
        expected_automation is None or automation_id != expected_automation
        or automation_identity.get("market_date") != trade_date
        or not isinstance(thread_id, str) or not thread_id.strip()
        or not isinstance(automation_identity.get("header_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", automation_identity["header_sha256"])
        or not isinstance(automation_identity.get("identity_proof"), str)
        or not automation_identity["identity_proof"].strip()
        or started_at.tzinfo is None
        or completed_at.tzinfo is None or completed_at < started_at
        or decision.get("automation") != "live_monitor"
        or decision.get("market_date") != trade_date
        or not isinstance(decision.get("run_id"), str)
        or risk_receipt.get("runtime") != "paper"
        or risk_receipt.get("book") != "B"
    ):
        raise ValueError("PAPER_PROTECTIVE_RECEIPT_INPUT_INVALID")
    journal_path = Path(repo_root).resolve() / "output/live/decision_journal.jsonl"
    decision_bytes = _canonical(decision)
    if not journal_path.is_file() or not any(
        _canonical(json.loads(raw)) == decision_bytes
        for raw in journal_path.read_bytes().splitlines() if raw.strip()
    ):
        raise ValueError("PAPER_PROTECTIVE_DECISION_JOURNAL_UNPROVEN")
    risk_sha = risk_receipt.get("receipt_sha256")
    unsigned_risk = {key: value for key, value in risk_receipt.items()
                     if key != "receipt_sha256"}
    if not isinstance(risk_sha, str) or risk_sha != _sha256(unsigned_risk):
        raise ValueError("PAPER_PROTECTIVE_RISK_HASH_INVALID")
    risk_path = (Path(repo_root).resolve()
                 / "output/live/kol_policy/account_risk/risk_receipts"
                 / f"{risk_sha}.json")
    if risk_path.is_symlink() or not risk_path.is_file():
        raise ValueError("PAPER_PROTECTIVE_RISK_RECEIPT_MISSING")
    archived_risk = json.loads(risk_path.read_text(encoding="utf-8"))
    if archived_risk != risk_receipt:
        raise ValueError("PAPER_PROTECTIVE_RISK_RECEIPT_MISMATCH")
    body = {
        "schema_version": "xiaocao-paper-protective-checkpoint.v1",
        "authority": 0, "trade_date": trade_date, "phase": phase,
        "automation_id": automation_id, "thread_id": thread_id,
        "automation_identity": automation_identity,
        "started_at": started_at.isoformat(), "completed_at": completed_at.isoformat(),
        "decision_journal_path": str(journal_path),
        "decision_run_id": decision["run_id"],
        "decision_row_sha256": hashlib.sha256(decision_bytes).hexdigest(),
        "risk_receipt_path": str(risk_path), "risk_receipt_sha256": risk_sha,
    }
    receipt = {**body, "receipt_sha256": _sha256(body)}
    target = (Path(private_root).resolve() / "protective_receipts" / trade_date
              / phase / f"{receipt['receipt_sha256']}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with temporary.open("xb") as stream:
        stream.write(_canonical(receipt) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return target


def read_paper_observation(
    repo_root: Path, *, trade_date: str, as_of: datetime, phase: str,
    automation_id: str, receipt_path: Path, receipt_sha256: str,
    private_root: Path = DEFAULT_ROOT,
    max_age_seconds: int = 300,
) -> dict[str, Any]:
    """Read and verify the exact producer-bound Paper protective receipt."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("PAPER_OBSERVATION_AWARE_CLOCK_REQUIRED")
    directory = Path(private_root).resolve() / "protective_receipts" / trade_date / phase
    path = Path(receipt_path)
    if (
        path.is_symlink() or not path.is_file()
        or path.resolve().parent != directory
        or path.name != f"{receipt_sha256}.json"
    ):
        raise ValueError("PAPER_PROTECTIVE_RECEIPT_EXACT_PATH_REQUIRED")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    claimed = receipt.get("receipt_sha256")
    if (
        claimed != receipt_sha256
        or claimed != _sha256({k: v for k, v in receipt.items()
                               if k != "receipt_sha256"})
    ):
        raise ValueError("PAPER_PROTECTIVE_RECEIPT_HASH_BINDING_INVALID")
    completed = _aware_local(receipt["completed_at"], timezone=as_of.tzinfo)
    if completed > as_of:
        raise ValueError("PAPER_PROTECTIVE_RECEIPT_FUTURE_CLOCK")
    age = (as_of - completed.astimezone(as_of.tzinfo)).total_seconds()
    if age < 0 or age > max_age_seconds:
        return {"status": "stale", "reason": "PAPER_PROTECTIVE_RECEIPT_STALE",
                "completed_at": completed.isoformat(), "age_seconds": age}
    identity = receipt.get("automation_identity")
    if (
        receipt.get("schema_version") != "xiaocao-paper-protective-checkpoint.v1"
        or receipt.get("authority") != 0
        or receipt.get("trade_date") != trade_date
        or receipt.get("phase") != phase
        or receipt.get("automation_id") != automation_id
        or not isinstance(receipt.get("thread_id"), str)
        or not receipt["thread_id"].strip()
        or not isinstance(identity, dict)
        or identity.get("automation_id") != automation_id
        or identity.get("thread_id") != receipt.get("thread_id")
        or identity.get("market_date") != trade_date
        or not isinstance(identity.get("header_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", identity["header_sha256"])
        or not isinstance(identity.get("identity_proof"), str)
        or not identity["identity_proof"].strip()
    ):
        raise ValueError("PAPER_PROTECTIVE_RECEIPT_IDENTITY_MISMATCH")
    journal_path = Path(repo_root).resolve() / "output/live/decision_journal.jsonl"
    if Path(receipt["decision_journal_path"]).resolve() != journal_path:
        raise ValueError("PAPER_PROTECTIVE_RECEIPT_PATH_MISMATCH")
    matched_row = None
    for raw in journal_path.read_bytes().splitlines():
        if not raw.strip():
            continue
        row = json.loads(raw)
        if row.get("run_id") == receipt.get("decision_run_id"):
            matched_row = row
    if (
        matched_row is None
        or hashlib.sha256(_canonical(matched_row)).hexdigest()
            != receipt.get("decision_row_sha256")
    ):
        raise ValueError("PAPER_PROTECTIVE_DECISION_BINDING_INVALID")
    risk_sha = receipt.get("risk_receipt_sha256")
    expected_risk_path = (Path(repo_root).resolve()
        / "output/live/kol_policy/account_risk/risk_receipts" / f"{risk_sha}.json")
    if Path(receipt["risk_receipt_path"]).resolve() != expected_risk_path:
        raise ValueError("PAPER_PROTECTIVE_RISK_PATH_MISMATCH")
    risk = json.loads(expected_risk_path.read_text(encoding="utf-8"))
    unsigned_risk = {key: value for key, value in risk.items() if key != "receipt_sha256"}
    if risk.get("receipt_sha256") != risk_sha or _sha256(unsigned_risk) != risk_sha:
        raise ValueError("PAPER_PROTECTIVE_RISK_BINDING_INVALID")
    return {
        "status": "attached", "label": "paper", "phase": phase,
        "automation_id": automation_id, "thread_id": receipt["thread_id"],
        "automation_identity": receipt["automation_identity"],
        "trade_date": trade_date, "started_at": receipt["started_at"],
        "completed_at": receipt["completed_at"], "age_seconds": age,
        "receipt_path": str(path), "receipt_sha256": receipt["receipt_sha256"],
        "row_sha256": receipt["decision_row_sha256"],
        "deterministic": matched_row.get("deterministic"),
        "posture": matched_row.get("posture"),
        "actions": matched_row.get("actions", []),
        "anomalies": matched_row.get("anomalies", []),
        "risk_receipt": risk, "risk_file_sha256": risk_sha,
        "risk_status": "attached",
    }


def build_intraday_review_input(
    *,
    trade_date: str,
    as_of: datetime,
    snapshot_root: Path = DEFAULT_ROOT,
    paper_checkpoint: Path | None = None,
    app_checkpoint: Path | None = None,
    expected_snapshot_fingerprint: str | None = None,
    expected_app_run_id: str | None = None,
    expected_app_file_sha256: str | None = None,
    paper_observation: dict[str, Any] | None = None,
    phase: str = "research",
) -> dict[str, Any]:
    """Bind the current live snapshot and completed protective receipts."""
    if phase not in {"research", "opening", "sparse"}:
        raise ValueError("INTRADAY_MORNING_PHASE_NOT_AUTHORIZED")
    snapshot = read_current_live(trade_date, as_of=as_of, root=snapshot_root)
    if snapshot.get("status") == "available":
        snapshot = validate_live_decision_input(
            snapshot, trade_date=trade_date, as_of=as_of
        )
    fingerprint = decision_input_fingerprint(snapshot)
    if (expected_snapshot_fingerprint is not None
            and fingerprint != expected_snapshot_fingerprint):
        raise ValueError("MORNING_SNAPSHOT_CLAIM_BINDING_CHANGED")
    checkpoints = {
        "paper": (paper_observation if paper_observation is not None
                  else _checkpoint(paper_checkpoint, label="paper")),
        "app": _checkpoint(app_checkpoint, label="app"),
    }
    if phase in {"opening", "sparse"}:
        if snapshot.get("status") != "available" or snapshot.get("mode") != "live":
            raise ValueError("CURRENT_LIVE_MORNING_SNAPSHOT_REQUIRED")
        if checkpoints["paper"].get("status") != "attached":
            raise ValueError("PROTECTIVE_CHECKPOINTS_REQUIRED_BEFORE_MORNING_REVIEW")
        expected_automation = (
            "xiaocao-intraday-monitor" if phase == "opening"
            else "xiaocao-intraday-monitor-05"
        )
        try:
            paper_observed = _aware_local(
                checkpoints["paper"].get("completed_at"), timezone=as_of.tzinfo,
            )
            paper_age = (
                as_of - paper_observed.astimezone(as_of.tzinfo)
            ).total_seconds()
        except (TypeError, ValueError):
            paper_age = -1
        if (
            checkpoints["paper"].get("phase") != phase
            or checkpoints["paper"].get("automation_id") != expected_automation
            or checkpoints["paper"].get("trade_date") != trade_date
            or not isinstance(checkpoints["paper"].get("automation_identity"), dict)
            or not isinstance(checkpoints["paper"].get("thread_id"), str)
            or not checkpoints["paper"]["thread_id"].strip()
            or not isinstance(checkpoints["paper"].get("deterministic"), dict)
            or not isinstance(checkpoints["paper"].get("actions"), list)
            or not isinstance(checkpoints["paper"].get("anomalies"), list)
            or checkpoints["paper"].get("risk_status") != "attached"
            or paper_age < 0
            or paper_age > 300
        ):
            raise ValueError("PAPER_PROTECTIVE_CHECKPOINT_CURRENT_RUN_REQUIRED")
        if not expected_app_run_id or not expected_app_file_sha256:
            raise ValueError("APP_PROTECTIVE_CHECKPOINT_EXACT_BINDING_REQUIRED")
        _validate_app_checkpoint(
            checkpoints["app"], trade_date=trade_date, phase=phase, as_of=as_of,
            expected_identity=checkpoints["paper"]["automation_identity"],
            paper_completed_at=paper_observed,
            expected_run_id=expected_app_run_id,
            expected_file_sha256=expected_app_file_sha256,
        )
    for label, checkpoint in checkpoints.items():
        bound_day = checkpoint.get("trade_date")
        if checkpoint.get("status") == "attached" and bound_day not in (None, trade_date):
            raise ValueError(f"{label.upper()}_CHECKPOINT_DATE_MISMATCH")
    local = as_of.astimezone(ZoneInfo("Asia/Shanghai"))
    next_consumer = None
    if phase == "sparse":
        for clock in (time(10, 55), time(13, 25), time(13, 55), time(14, 25)):
            candidate = datetime.combine(local.date(), clock, tzinfo=local.tzinfo)
            if candidate > local:
                next_consumer = candidate
                break
    expires_at = (datetime.fromisoformat(snapshot["expires_at"].replace("Z", "+00:00"))
                  if snapshot.get("status") == "available" else None)
    formal_review_eligible = bool(
        phase == "sparse" and next_consumer is not None and expires_at is not None
        and next_consumer < expires_at
    )
    value = {
        "schema_version": "xiaocao-intraday-morning-review-input.v1",
        "authority": 0,
        "trade_date": trade_date,
        "phase": phase,
        "as_of": as_of.isoformat(),
        "morning_snapshot": snapshot,
        "morning_snapshot_fingerprint": fingerprint,
        "checkpoints": checkpoints,
        "instructions": {
            "full_replacement": True,
            "review_holdings_risk_and_unexecuted_plans": True,
            "protective_results_precede_optional_semantic_review": True,
            "independent_review_and_existing_policy_publication_required": True,
            "no_direct_order_or_ledger_authority": True,
            "no_ttl_extension_or_plan_reset": True,
            "app_and_paper_effects_must_remain_separate": True,
            "next_legal_policy_consumer": next_consumer.isoformat() if next_consumer else None,
            "formal_review_eligible": formal_review_eligible,
            "observation_only": not formal_review_eligible,
            "maximum_policy_valid_until": snapshot.get("expires_at"),
        },
    }
    return {**value, "input_sha256": _sha256(value)}


def write_private_input(
    root: Path, value: dict[str, Any], *, private_boundary: Path = DEFAULT_ROOT,
) -> Path:
    expected = value.get("input_sha256")
    if expected != _sha256({k: v for k, v in value.items() if k != "input_sha256"}):
        raise ValueError("INTRADAY_MORNING_INPUT_HASH_INVALID")
    resolved_root = Path(root).resolve()
    boundary = Path(private_boundary).resolve()
    if resolved_root != boundary and boundary not in resolved_root.parents:
        raise ValueError("INTRADAY_MORNING_PRIVATE_ROOT_REQUIRED")
    day = str(value.get("trade_date") or "unknown")
    target = resolved_root / "intraday_inputs" / day / f"{expected}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if target.is_symlink() or json.loads(target.read_text(encoding="utf-8")) != value:
            raise ValueError("INTRADAY_MORNING_INPUT_CONFLICT")
        return target
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with temporary.open("xb") as stream:
        stream.write(_canonical(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return target
