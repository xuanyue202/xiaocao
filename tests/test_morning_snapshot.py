from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from xiaocao.kol.morning_snapshot import (
    MorningSnapshotError, decision_input_fingerprint, read_current_live,
    read_live_revision_as_of, read_replay_revision,
)


NOW = datetime.fromisoformat("2026-12-15T09:25:54+08:00")


def _write(root: Path, *, mode: str, session: str = "s1", revision: int = 1,
           observed: datetime | None = None, expires: datetime | None = None,
           view: str = "明确跟随某模式") -> Path:
    observed = observed or NOW - timedelta(seconds=10)
    expires = expires or NOW + timedelta(minutes=30)
    day = observed.date().isoformat()
    mailbox = "xiaocao.morning.v1" if mode == "live" else "xiaocao.morning.replay.v1"
    message = {
        "mailbox_id": mailbox, "message_id": f"m-{mode}-{session}-{revision}",
        "message_type": "xiaocao.morning.snapshot", "schema_version": 1,
        "subject": "snapshot", "correlation_id": session,
        "payload": {
            "mode": mode, "session": session, "day": day,
            "revision": revision, "observed_at": observed.isoformat(),
            "expires_at": expires.isoformat(), "authority": 0,
            "source_sha256": "a" * 64, "through_sec": revision * 120,
            "views": [{"topic": "模式", "view": view, "condition": "当前",
                       "evidence": view}],
        },
    }
    body = {key: message.get(key) for key in (
        "mailbox_id", "message_id", "message_type", "schema_version", "subject",
        "correlation_id", "payload")}
    message["content_sha256"] = hashlib.sha256(json.dumps(
        body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    record = {"record_schema_version": 1, "message": message,
              "received_at": observed.isoformat(),
              "ack": {"status": "acked", "receipt": {
                  "message_id": message["message_id"], "mailbox_id": mailbox,
                  "content_sha256": message["content_sha256"],
                  "acked_at": observed.isoformat()}}}
    base = root / "state" / mode / day / session
    path = (base / "current.json" if mode == "live" else
            base / "revisions" / f"{revision:08d}-{message['message_id']}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False))
    return path


def test_production_reader_only_returns_current_valid_live(tmp_path):
    path = _write(tmp_path, mode="live")
    value = read_current_live("2026-12-15", as_of=NOW, root=tmp_path)
    assert value["status"] == "available" and value["mode"] == "live"
    assert value["authority"] == 0 and value["source"]["local_record_path"] == str(path)
    _write(tmp_path, mode="replay", session="replay")
    assert read_current_live("2026-12-15", as_of=NOW, root=tmp_path) == value


def test_live_reader_fails_closed_for_missing_expired_conflict_and_hash(tmp_path):
    assert read_current_live("2026-12-15", as_of=NOW, root=tmp_path)["status"] == "missing"
    _write(tmp_path, mode="live", expires=NOW)
    assert read_current_live("2026-12-15", as_of=NOW, root=tmp_path)["status"] == "unavailable"
    tmp_path2 = tmp_path / "other"
    _write(tmp_path2, mode="live", session="a")
    _write(tmp_path2, mode="live", session="b", view="不同观点")
    assert read_current_live("2026-12-15", as_of=NOW, root=tmp_path2)["status"] == "conflict"
    bad = _write(tmp_path / "bad", mode="live")
    record = json.loads(bad.read_text())
    record["message"]["payload"]["views"][0]["view"] = "tampered"
    bad.write_text(json.dumps(record))
    assert read_current_live("2026-12-15", as_of=NOW, root=tmp_path / "bad")["status"] == "unavailable"
    future = _write(tmp_path / "future", mode="live")
    record = json.loads(future.read_text())
    later = (NOW + timedelta(seconds=1)).isoformat()
    record["received_at"] = later
    record["ack"]["receipt"]["acked_at"] = later
    future.write_text(json.dumps(record))
    unavailable = read_current_live("2026-12-15", as_of=NOW, root=tmp_path / "future")
    assert unavailable["status"] == "unavailable"
    assert unavailable["conflicts"] == ["FUTURE_OR_WRONG_DAY"]
    mixed = tmp_path / "mixed"
    _write(mixed, mode="live", session="good")
    bad = _write(mixed, mode="live", session="bad")
    record = json.loads(bad.read_text())
    record["message"]["content_sha256"] = "f" * 64
    bad.write_text(json.dumps(record))
    result = read_current_live("2026-12-15", as_of=NOW, root=mixed)
    assert result["status"] == "conflict" and result["views"] == []
    assert "MORNING_SNAPSHOT_HASH_MISMATCH" in result["conflicts"]


def test_replay_requires_exact_explicit_revision(tmp_path):
    _write(tmp_path, mode="replay", session="session", revision=2)
    value = read_replay_revision(
        "2026-12-15", session="session", revision=2, as_of=NOW, root=tmp_path)
    assert value["mode"] == "replay" and value["revision"] == 2
    with pytest.raises(MorningSnapshotError, match="NOT_UNIQUE"):
        read_replay_revision(
            "2026-12-15", session="session", revision=1, as_of=NOW, root=tmp_path)


def test_point_in_time_live_reader_uses_revisions_not_current_or_later(tmp_path):
    current = _write(tmp_path, mode="live", revision=1, view="first")
    revisions = current.parent / "revisions"
    revisions.mkdir()
    first = revisions / "00000001-first.json"
    first.write_bytes(current.read_bytes())
    later_current = _write(tmp_path, mode="live", revision=2,
                           observed=NOW + timedelta(seconds=10), view="later")
    (revisions / "00000002-later.json").write_bytes(later_current.read_bytes())
    value = read_live_revision_as_of("2026-12-15", as_of=NOW, root=tmp_path)
    assert value["status"] == "available" and value["revision"] == 1
    assert value["views"][0]["view"] == "first"
    assert "/revisions/" in value["source"]["local_record_path"]


def test_point_in_time_live_reader_rejects_same_revision_conflict(tmp_path):
    current = _write(tmp_path, mode="live", revision=1, view="first")
    revisions = current.parent / "revisions"
    revisions.mkdir()
    (revisions / "00000001-first.json").write_bytes(current.read_bytes())
    other_root = tmp_path / "other"
    other = _write(other_root, mode="live", revision=1, view="conflict")
    (revisions / "00000001-conflict.json").write_bytes(other.read_bytes())
    result = read_live_revision_as_of("2026-12-15", as_of=NOW, root=tmp_path)
    assert result["status"] == "conflict"
    assert result["conflicts"] == ["SAME_REVISION_HASH_CONFLICT:s1:1"]


def test_point_in_time_live_reader_does_not_revive_lower_revision_after_expiry(tmp_path):
    current = _write(tmp_path, mode="live", revision=1, view="old")
    revisions = current.parent / "revisions"
    revisions.mkdir()
    (revisions / "00000001-old.json").write_bytes(current.read_bytes())
    newer = _write(tmp_path, mode="live", revision=2,
                   observed=NOW - timedelta(seconds=5), expires=NOW, view="withdrawn")
    (revisions / "00000002-new.json").write_bytes(newer.read_bytes())
    result = read_live_revision_as_of("2026-12-15", as_of=NOW, root=tmp_path)
    assert result["status"] == "unavailable"
    assert result["gaps"] == ["LATEST_LIVE_REVISION_EXPIRED"]


def test_decision_input_fingerprint_ignores_read_clock_and_path(tmp_path):
    _write(tmp_path, mode="live")
    first = read_current_live("2026-12-15", as_of=NOW, root=tmp_path)
    later = read_current_live(
        "2026-12-15", as_of=NOW + timedelta(seconds=30), root=tmp_path
    )
    later["source"]["local_record_path"] = "/different/private/path/current.json"
    assert decision_input_fingerprint(first) == decision_input_fingerprint(later)


def test_decision_input_fingerprint_changes_on_replacement_and_expiry(tmp_path):
    path = _write(tmp_path, mode="live", expires=NOW + timedelta(seconds=5))
    available = read_current_live("2026-12-15", as_of=NOW, root=tmp_path)
    expired = read_current_live(
        "2026-12-15", as_of=NOW + timedelta(seconds=5), root=tmp_path
    )
    assert decision_input_fingerprint(available) != decision_input_fingerprint(expired)
    path.unlink()
    _write(tmp_path, mode="live", revision=2, view="完整替换后的观点")
    replacement = read_current_live("2026-12-15", as_of=NOW, root=tmp_path)
    assert decision_input_fingerprint(available) != decision_input_fingerprint(replacement)
