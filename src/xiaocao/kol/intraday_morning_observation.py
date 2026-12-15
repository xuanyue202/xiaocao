"""Validate and persist an authority-zero post-protection model observation."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from .morning_snapshot import DEFAULT_ROOT, validate_live_decision_input


_RUNTIME_FIELDS = {
    "status", "holding_effects", "risk_effects", "unexecuted_plan_effects", "reasons",
}
_STATUSES = {"changed", "unchanged", "not_evaluable"}


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _time(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("INTRADAY_OBSERVATION_AWARE_TIME_REQUIRED")
    return parsed


def _validate_checkpoint_freshness(
    input_value: dict[str, Any], *, now: datetime, max_age_seconds: int = 300,
) -> None:
    checkpoints = input_value.get("checkpoints")
    if not isinstance(checkpoints, dict):
        raise ValueError("INTRADAY_OBSERVATION_CHECKPOINTS_INVALID")
    paper = checkpoints.get("paper") or {}
    app = checkpoints.get("app") or {}
    clocks = (
        input_value.get("as_of"), paper.get("completed_at"),
        app.get("run_observed_at"),
    )
    for raw in clocks:
        observed = _time(raw)
        age = (now - observed.astimezone(now.tzinfo)).total_seconds()
        if age < 0 or age > max_age_seconds:
            raise ValueError("INTRADAY_OBSERVATION_CHECKPOINT_STALE")


def load_private_input(
    path: Path, *, root: Path = DEFAULT_ROOT, now: datetime | None = None,
) -> dict[str, Any]:
    """Load only a content-addressed input produced inside the private inbox."""
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError("INTRADAY_OBSERVATION_INPUT_REGULAR_FILE_REQUIRED")
    try:
        value = json.loads(candidate.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("INTRADAY_OBSERVATION_INPUT_JSON_INVALID") from exc
    if not isinstance(value, dict):
        raise ValueError("INTRADAY_OBSERVATION_INPUT_INVALID")
    if (
        value.get("schema_version") != "xiaocao-intraday-morning-review-input.v1"
        or value.get("authority") != 0
        or value.get("phase") not in {"opening", "sparse"}
    ):
        raise ValueError("INTRADAY_OBSERVATION_INPUT_INVALID")
    claimed = value.get("input_sha256")
    unsigned = {key: item for key, item in value.items() if key != "input_sha256"}
    if not isinstance(claimed, str) or claimed != hashlib.sha256(_canonical(unsigned)).hexdigest():
        raise ValueError("INTRADAY_OBSERVATION_INPUT_HASH_INVALID")
    day = value.get("trade_date")
    expected = (Path(root).resolve() / "intraday_inputs" / str(day)
                / f"{claimed}.json")
    if candidate.resolve() != expected:
        raise ValueError("INTRADAY_OBSERVATION_PRIVATE_INPUT_REQUIRED")
    actual_now = now or datetime.now().astimezone()
    _validate_checkpoint_freshness(value, now=actual_now)
    validate_live_decision_input(
        value.get("morning_snapshot"), trade_date=str(day), as_of=actual_now,
    )
    return value


def validate_observation(
    input_value: dict[str, Any], assessment: Any, *, now: datetime | None = None,
) -> dict[str, Any]:
    if input_value.get("schema_version") != "xiaocao-intraday-morning-review-input.v1":
        raise ValueError("INTRADAY_OBSERVATION_INPUT_INVALID")
    if input_value.get("phase") not in {"opening", "sparse"}:
        raise ValueError("INTRADAY_OBSERVATION_PHASE_NOT_AUTHORIZED")
    snapshot = input_value.get("morning_snapshot") or {}
    if snapshot.get("status") != "available" or snapshot.get("mode") != "live":
        raise ValueError("INTRADAY_OBSERVATION_CURRENT_LIVE_REQUIRED")
    claimed_input_sha = input_value.get("input_sha256")
    unsigned_input = {key: value for key, value in input_value.items()
                      if key != "input_sha256"}
    if claimed_input_sha != hashlib.sha256(_canonical(unsigned_input)).hexdigest():
        raise ValueError("INTRADAY_OBSERVATION_INPUT_HASH_INVALID")
    actual_now = now or datetime.now().astimezone()
    if actual_now.tzinfo is None or actual_now.utcoffset() is None:
        raise ValueError("INTRADAY_OBSERVATION_AWARE_TIME_REQUIRED")
    _validate_checkpoint_freshness(input_value, now=actual_now)
    validate_live_decision_input(
        snapshot, trade_date=input_value["trade_date"], as_of=actual_now
    )
    required = {
        "schema_version", "authority", "input_sha256", "assessed_at", "model_id",
        "model_thread_id", "scope", "paper", "app", "formal_policy_effect",
        "execution_effect", "gaps",
    }
    if not isinstance(assessment, dict) or set(assessment) != required:
        raise ValueError("INTRADAY_OBSERVATION_SCHEMA_INVALID")
    if (
        assessment.get("schema_version") != "xiaocao-intraday-morning-observation.v1"
        or assessment.get("authority") != 0
        or assessment.get("input_sha256") != input_value.get("input_sha256")
        or assessment.get("scope") != "research_observer"
        or assessment.get("formal_policy_effect") != "none"
        or assessment.get("execution_effect") != "none"
        or not isinstance(assessment.get("model_id"), str)
        or not assessment["model_id"].strip()
        or assessment["model_id"].startswith("REPLACE_WITH_")
        or not isinstance(assessment.get("model_thread_id"), str)
        or not assessment["model_thread_id"].strip()
        or assessment["model_thread_id"].startswith("REPLACE_WITH_")
        or not isinstance(assessment.get("gaps"), list)
        or any(not isinstance(item, str) for item in assessment["gaps"])
    ):
        raise ValueError("INTRADAY_OBSERVATION_SCHEMA_INVALID")
    assessed_at = _time(assessment["assessed_at"])
    clock_gap = abs((actual_now - assessed_at).total_seconds())
    if (assessed_at < _time(input_value["as_of"])
            or assessed_at >= _time(snapshot["expires_at"])
            or actual_now >= _time(snapshot["expires_at"])
            or clock_gap > 120):
        raise ValueError("INTRADAY_OBSERVATION_TIME_INVALID")
    for runtime in ("paper", "app"):
        value = assessment.get(runtime)
        if not isinstance(value, dict) or set(value) != _RUNTIME_FIELDS:
            raise ValueError("INTRADAY_OBSERVATION_RUNTIME_SCHEMA_INVALID")
        if value.get("status") not in _STATUSES:
            raise ValueError("INTRADAY_OBSERVATION_RUNTIME_SCHEMA_INVALID")
        for field in _RUNTIME_FIELDS - {"status"}:
            if not isinstance(value.get(field), list) or any(
                not isinstance(item, str) for item in value[field]
            ):
                raise ValueError("INTRADAY_OBSERVATION_RUNTIME_SCHEMA_INVALID")
    body = dict(assessment)
    body["observation_sha256"] = hashlib.sha256(_canonical(assessment)).hexdigest()
    return body


def write_observation(
    root: Path, input_value: dict[str, Any], value: dict[str, Any],
    *, private_boundary: Path = DEFAULT_ROOT,
) -> Path:
    resolved_root = Path(root).resolve()
    boundary = Path(private_boundary).resolve()
    if resolved_root != boundary and boundary not in resolved_root.parents:
        raise ValueError("INTRADAY_OBSERVATION_PRIVATE_ROOT_REQUIRED")
    target = (resolved_root / "intraday_observations" / input_value["trade_date"]
              / f"{value['observation_sha256']}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if target.is_symlink() or json.loads(target.read_text(encoding="utf-8")) != value:
            raise ValueError("INTRADAY_OBSERVATION_CONFLICT")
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
