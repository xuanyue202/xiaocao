"""Read verified authority-zero Xiaocao morning snapshots for decision review.

Production callers are intentionally limited to the current-day ``live`` cache.
Historical replay requires an explicit session and revision through the separate
``read_replay_revision`` entry point, so a replay can never become a normal
morning decision input by configuration accident.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_ROOT = Path.home() / ".local" / "share" / "xiaocao-morning-inbox"
HASH_FIELDS = (
    "mailbox_id", "message_id", "message_type", "schema_version", "subject",
    "correlation_id", "payload",
)
PAYLOAD_FIELDS = {
    "mode", "session", "day", "revision", "observed_at", "expires_at",
    "authority", "source_sha256", "views", "through_sec",
}
VIEW_FIELDS = {"topic", "view", "condition", "evidence"}
MAILBOX_BY_MODE = {
    "live": "xiaocao.morning.v1",
    "replay": "xiaocao.morning.replay.v1",
}
SHA256_RE = re.compile(r"[0-9a-f]{64}")
SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")


class MorningSnapshotError(ValueError):
    """A local cache record failed the independent consumer validation."""


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise MorningSnapshotError("MORNING_SNAPSHOT_TIME_INVALID")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MorningSnapshotError("MORNING_SNAPSHOT_TIME_INVALID") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise MorningSnapshotError("MORNING_SNAPSHOT_TIME_INVALID")
    return result


def _content_sha256(message: dict[str, Any]) -> str:
    value = {field: message.get(field) for field in HASH_FIELDS}
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def decision_input_fingerprint(value: dict[str, Any]) -> str:
    """Stable semantic identity for a live decision input.

    Read clocks and local paths are intentionally excluded.  A new full
    replacement, withdrawal/expiry, or integrity conflict changes the digest;
    merely observing the same record at a later sparse checkpoint does not.
    """
    source = value.get("source") if isinstance(value.get("source"), dict) else {}
    stable = {
        "schema_version": value.get("schema_version"),
        "authority": value.get("authority"),
        "status": value.get("status"),
        "mode": value.get("mode"),
        "day": value.get("day"),
        "session": value.get("session"),
        "revision": value.get("revision"),
        "observed_at": value.get("observed_at"),
        "expires_at": value.get("expires_at"),
        "through_sec": value.get("through_sec"),
        "views": value.get("views", []),
        "source": {
            field: source.get(field)
            for field in (
                "mailbox_id", "message_id", "content_sha256", "source_sha256",
            )
        },
        "gaps": value.get("gaps", []),
        "conflicts": value.get("conflicts", []),
    }
    encoded = json.dumps(
        stable, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _read_record(path: Path, *, expected_mode: str) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise MorningSnapshotError("MORNING_SNAPSHOT_REGULAR_FILE_REQUIRED")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MorningSnapshotError("MORNING_SNAPSHOT_RECORD_INVALID") from exc
    if not isinstance(record, dict) or record.get("record_schema_version") != 1:
        raise MorningSnapshotError("MORNING_SNAPSHOT_RECORD_INVALID")
    message = record.get("message")
    validate_snapshot_message(message, expected_mode=expected_mode)
    ack = record.get("ack") or {}
    receipt = ack.get("receipt") or {}
    if (
        ack.get("status") != "acked"
        or receipt.get("content_sha256") != message["content_sha256"]
        or receipt.get("message_id") != message["message_id"]
        or receipt.get("mailbox_id") != message["mailbox_id"]
    ):
        raise MorningSnapshotError("MORNING_SNAPSHOT_ACK_UNPROVEN")
    return record


def validate_snapshot_message(message: Any, *, expected_mode: str) -> tuple[datetime, datetime]:
    """Validate the immutable wire content independently of receiver ACK state."""
    if not isinstance(message, dict):
        raise MorningSnapshotError("MORNING_SNAPSHOT_MESSAGE_INVALID")
    payload = message.get("payload")
    if (
        message.get("mailbox_id") != MAILBOX_BY_MODE[expected_mode]
        or message.get("message_type") != "xiaocao.morning.snapshot"
        or type(message.get("schema_version")) is not int
        or message["schema_version"] != 1
        or not isinstance(message.get("subject"), str)
        or not isinstance(message.get("correlation_id"), str)
        or not SAFE_ID_RE.fullmatch(message["correlation_id"])
        or not isinstance(message.get("message_id"), str)
        or not SAFE_ID_RE.fullmatch(message["message_id"])
        or not isinstance(payload, dict)
        or set(payload) != PAYLOAD_FIELDS
        or payload.get("mode") != expected_mode
    ):
        raise MorningSnapshotError("MORNING_SNAPSHOT_MESSAGE_INVALID")
    claimed = message.get("content_sha256")
    if not isinstance(claimed, str) or not SHA256_RE.fullmatch(claimed):
        raise MorningSnapshotError("MORNING_SNAPSHOT_HASH_INVALID")
    if _content_sha256(message) != claimed:
        raise MorningSnapshotError("MORNING_SNAPSHOT_HASH_MISMATCH")
    if (
        payload.get("authority") != 0
        or isinstance(payload.get("authority"), bool)
        or not isinstance(payload.get("revision"), int)
        or isinstance(payload.get("revision"), bool)
        or payload["revision"] <= 0
        or not isinstance(payload.get("session"), str)
        or not payload["session"].isascii()
        or not SAFE_ID_RE.fullmatch(payload["session"])
        or not isinstance(payload.get("source_sha256"), str)
        or not SHA256_RE.fullmatch(payload["source_sha256"])
        or isinstance(payload.get("through_sec"), bool)
        or not isinstance(payload.get("through_sec"), (int, float))
        or not math.isfinite(float(payload["through_sec"]))
        or float(payload["through_sec"]) < 0
    ):
        raise MorningSnapshotError("MORNING_SNAPSHOT_PAYLOAD_INVALID")
    observed, expires = _time(payload["observed_at"]), _time(payload["expires_at"])
    if observed > expires or observed.astimezone(TZ).date().isoformat() != payload.get("day"):
        raise MorningSnapshotError("MORNING_SNAPSHOT_PAYLOAD_INVALID")
    views = payload.get("views")
    if not isinstance(views, list) or any(
        not isinstance(view, dict)
        or set(view) != VIEW_FIELDS
        or any(not isinstance(view[field], str) for field in VIEW_FIELDS)
        for view in views
    ):
        raise MorningSnapshotError("MORNING_SNAPSHOT_VIEWS_INVALID")
    return observed, expires


def _decision_input(record: dict[str, Any], path: Path, *, as_of: datetime) -> dict[str, Any]:
    message = record["message"]
    payload = message["payload"]
    return {
        "schema_version": "xiaocao-morning-decision-input.v1",
        "authority": 0,
        "status": "available",
        "mode": payload["mode"],
        "day": payload["day"],
        "session": payload["session"],
        "revision": payload["revision"],
        "observed_at": payload["observed_at"],
        "expires_at": payload["expires_at"],
        "through_sec": payload["through_sec"],
        "views": payload["views"],
        "source": {
            "mailbox_id": message["mailbox_id"],
            "message_id": message["message_id"],
            "content_sha256": message["content_sha256"],
            "source_sha256": payload["source_sha256"],
            "local_record_path": str(path.resolve()),
            "received_at": record.get("received_at"),
            "acked_at": (record.get("ack") or {}).get("receipt", {}).get("acked_at"),
        },
        "read_at": as_of.isoformat(),
        "constraints": {
            "full_replacement": True,
            "policy_authority": "none",
            "frozen_candidates_only": True,
            "explicit_mapping_and_independent_review_required": True,
            "account_risk_execution_gates_unchanged": True,
        },
        "gaps": [],
        "conflicts": [],
    }


def validate_live_decision_input(
    value: Any, *, trade_date: str, as_of: datetime
) -> dict[str, Any]:
    """Re-read and bind the local live record at the actual model boundary."""
    if not isinstance(value, dict) or not isinstance(value.get("source"), dict):
        raise MorningSnapshotError("MORNING_LIVE_INPUT_INVALID")
    if (
        value.get("schema_version") != "xiaocao-morning-decision-input.v1"
        or value.get("authority") != 0
        or isinstance(value.get("authority"), bool)
        or value.get("status") != "available"
        or value.get("mode") != "live"
        or value.get("day") != trade_date
        or as_of.tzinfo is None
        or as_of.utcoffset() is None
    ):
        raise MorningSnapshotError("MORNING_LIVE_INPUT_INVALID")
    path_value = value["source"].get("local_record_path")
    if not isinstance(path_value, str):
        raise MorningSnapshotError("MORNING_LIVE_INPUT_RECORD_REQUIRED")
    path = Path(path_value)
    if (
        path.name != "current.json"
        or len(path.parents) < 5
        or path.parent.name != value.get("session")
        or path.parent.parent.name != trade_date
        or path.parent.parent.parent.name != "live"
        or path.parent.parent.parent.parent.name != "state"
    ):
        raise MorningSnapshotError("MORNING_LIVE_INPUT_RECORD_PATH_INVALID")
    root = path.parents[4]
    read_at = _time(value.get("read_at"))
    record = _read_record(path, expected_mode="live")
    gaps = value.get("gaps")
    if (not isinstance(gaps, list) or any(gap != "EXPIRED" for gap in gaps)
            or value.get("conflicts") != []):
        raise MorningSnapshotError("MORNING_LIVE_INPUT_BINDING_MISMATCH")
    original = _decision_input(record, path, as_of=read_at)
    original["gaps"] = gaps
    if original != value:
        raise MorningSnapshotError("MORNING_LIVE_INPUT_BINDING_MISMATCH")
    boundary = read_current_live(trade_date, as_of=as_of, root=root)
    if (
        boundary.get("status") != "available"
        or boundary.get("source", {}).get("content_sha256")
        != value["source"].get("content_sha256")
    ):
        raise MorningSnapshotError("MORNING_LIVE_INPUT_BOUNDARY_CHANGED")
    return boundary


def read_current_live(
    trade_date: str, *, as_of: datetime, root: Path = DEFAULT_ROOT
) -> dict[str, Any]:
    """Return one verified current live snapshot, or an explicit non-actionable gap."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise MorningSnapshotError("MORNING_SNAPSHOT_AWARE_AS_OF_REQUIRED")
    if as_of.astimezone(TZ).date().isoformat() != trade_date:
        return {
            "schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
            "status": "date_mismatch", "mode": "live", "day": trade_date,
            "views": [], "gaps": ["CURRENT_DAY_REQUIRED"], "conflicts": [],
            "read_at": as_of.isoformat(),
        }
    base = Path(root) / "state" / "live" / trade_date
    paths = sorted(base.glob("*/current.json")) if base.is_dir() else []
    valid: list[tuple[Path, dict[str, Any]]] = []
    unavailable: list[str] = []
    integrity_failures: list[str] = []
    for path in paths:
        try:
            record = _read_record(path, expected_mode="live")
            payload = record["message"]["payload"]
            received_at = _time(record.get("received_at"))
            acked_at = _time((record.get("ack") or {}).get("receipt", {}).get("acked_at"))
            if (payload["day"] != trade_date or _time(payload["observed_at"]) > as_of
                    or received_at > as_of or acked_at > as_of):
                integrity_failures.append("FUTURE_OR_WRONG_DAY")
            elif as_of >= _time(payload["expires_at"]):
                unavailable.append("EXPIRED")
            else:
                valid.append((path, record))
        except MorningSnapshotError as exc:
            integrity_failures.append(str(exc))
    if integrity_failures:
        return {
            "schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
            "status": "conflict" if valid else "unavailable", "mode": "live",
            "day": trade_date, "views": [], "gaps": sorted(set(unavailable)),
            "conflicts": sorted(set(integrity_failures)), "read_at": as_of.isoformat(),
        }
    if not valid:
        return {
            "schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
            "status": "missing" if not paths else "unavailable", "mode": "live",
            "day": trade_date, "views": [],
            "gaps": sorted(set(unavailable or ["NO_CURRENT_LIVE_SNAPSHOT"])),
            "conflicts": [], "read_at": as_of.isoformat(),
        }
    identities = {
        (record["message"]["payload"]["session"], record["message"]["content_sha256"])
        for _, record in valid
    }
    if len(identities) != 1:
        return {
            "schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
            "status": "conflict", "mode": "live", "day": trade_date, "views": [],
            "gaps": [], "conflicts": [
                {"session": session, "content_sha256": digest}
                for session, digest in sorted(identities)
            ], "read_at": as_of.isoformat(),
        }
    path, record = valid[0]
    result = _decision_input(record, path, as_of=as_of)
    result["gaps"] = sorted(set(unavailable))
    return result


def read_live_revision_as_of(
    trade_date: str, *, as_of: datetime, root: Path = DEFAULT_ROOT,
) -> dict[str, Any]:
    """Read the immutable live revision that was actually available at ``as_of``.

    This is a research-only point-in-time reader.  It never falls back to
    ``current.json`` and ignores later revisions rather than backfilling them.
    """
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise MorningSnapshotError("MORNING_SNAPSHOT_AWARE_AS_OF_REQUIRED")
    base = Path(root) / "state" / "live" / trade_date
    paths = sorted(base.glob("*/revisions/*.json")) if base.is_dir() else []
    arrived: dict[str, dict[int, list[tuple[Path, dict[str, Any]]]]] = {}
    conflicts: list[str] = []
    for path in paths:
        try:
            record = _read_record(path, expected_mode="live")
            payload = record["message"]["payload"]
            if payload["day"] != trade_date:
                conflicts.append("WRONG_DAY")
                continue
            available = max(
                _time(payload["observed_at"]), _time(record.get("received_at")),
                _time((record.get("ack") or {}).get("receipt", {}).get("acked_at")),
            )
            if available <= as_of:
                arrived.setdefault(payload["session"], {}).setdefault(
                    payload["revision"], []).append((path, record))
        except MorningSnapshotError as exc:
            conflicts.append(str(exc))
    if conflicts:
        return {"schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
                "status": "conflict", "mode": "live", "day": trade_date, "views": [],
                "gaps": [], "conflicts": sorted(set(conflicts)), "read_at": as_of.isoformat()}
    selected = []
    superseded_or_expired = False
    for session, revisions in arrived.items():
        for revision, values in revisions.items():
            hashes = {item[1]["message"]["content_sha256"] for item in values}
            if len(hashes) != 1:
                conflicts.append(f"SAME_REVISION_HASH_CONFLICT:{session}:{revision}")
        if conflicts:
            continue
        highest = max(revisions)
        path, record = revisions[highest][0]
        if as_of >= _time(record["message"]["payload"]["expires_at"]):
            superseded_or_expired = True
            continue
        selected.append((path, record))
    if conflicts:
        return {"schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
                "status": "conflict", "mode": "live", "day": trade_date, "views": [],
                "gaps": [], "conflicts": sorted(set(conflicts)), "read_at": as_of.isoformat()}
    if not selected:
        return {"schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
                "status": "missing" if not paths else "unavailable", "mode": "live",
                "day": trade_date, "views": [], "gaps": [
                    "LATEST_LIVE_REVISION_EXPIRED" if superseded_or_expired
                    else "NO_LIVE_REVISION_AS_OF"],
                "conflicts": [], "read_at": as_of.isoformat()}
    identities = {(item[1]["message"]["payload"]["session"],
                   item[1]["message"]["content_sha256"]) for item in selected}
    if len(identities) != 1:
        return {"schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
                "status": "conflict", "mode": "live", "day": trade_date, "views": [],
                "gaps": [], "conflicts": ["MULTIPLE_LIVE_SESSIONS_AS_OF"],
                "read_at": as_of.isoformat()}
    path, record = selected[0]
    result = _decision_input(record, path, as_of=as_of)
    result["constraints"]["point_in_time_immutable_revision"] = True
    return result


def read_replay_revision(
    trade_date: str, *, session: str, revision: int, as_of: datetime,
    root: Path = DEFAULT_ROOT,
) -> dict[str, Any]:
    """Read one explicit replay revision; never used by the production adapter."""
    if not SAFE_ID_RE.fullmatch(session) or revision <= 0:
        raise MorningSnapshotError("MORNING_REPLAY_ID_INVALID")
    directory = Path(root) / "state" / "replay" / trade_date / session / "revisions"
    matches = sorted(directory.glob(f"{revision:08d}-*.json"))
    if len(matches) != 1:
        raise MorningSnapshotError("MORNING_REPLAY_REVISION_NOT_UNIQUE")
    record = _read_record(matches[0], expected_mode="replay")
    payload = record["message"]["payload"]
    if payload["day"] != trade_date or payload["session"] != session or payload["revision"] != revision:
        raise MorningSnapshotError("MORNING_REPLAY_BINDING_MISMATCH")
    return _decision_input(record, matches[0], as_of=as_of)
