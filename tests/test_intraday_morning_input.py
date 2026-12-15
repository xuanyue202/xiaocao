from __future__ import annotations

import hashlib
import json
from datetime import timedelta

import pytest

from tests.test_morning_snapshot import NOW, _write
from xiaocao.kol.intraday_morning_input import (
    build_intraday_review_input,
    read_paper_observation,
    write_paper_protective_receipt,
    write_private_input,
)


def _identity(*, phase: str = "opening") -> dict:
    return {
        "automation_id": ("xiaocao-intraday-monitor" if phase == "opening"
                          else "xiaocao-intraday-monitor-05"),
        "thread_id": "thread-current", "market_date": "2026-12-15",
        "header_sha256": "a" * 64,
        "identity_proof": "initial_header_verified",
    }
from xiaocao.kol.intraday_morning_observation import (
    load_private_input,
    validate_observation,
    write_observation,
)


def _paper_checkpoint(*, phase: str = "opening") -> dict:
    return {
        "status": "attached", "label": "paper", "trade_date": "2026-12-15",
        "phase": phase,
        "automation_id": ("xiaocao-intraday-monitor" if phase == "opening"
                          else "xiaocao-intraday-monitor-05"),
        "thread_id": "thread-current", "automation_identity": _identity(phase=phase),
        "started_at": (NOW - timedelta(seconds=60)).isoformat(),
        "completed_at": (NOW - timedelta(seconds=30)).isoformat(),
        "deterministic": {"open_positions": 0}, "actions": [], "anomalies": [],
        "risk_status": "attached", "risk_receipt": {"status": "NORMAL"},
    }


def _app_checkpoint(path, *, phase: str = "opening", status: str = "no_action"):
    run_id = f"2026-12-15-{phase}-{NOW.strftime('%Y%m%dT%H%M%S%f%z')}-123"
    path.write_text(json.dumps({
        "trade_date": "2026-12-15", "phase": phase, "status": status,
        "run_id": run_id,
        "automation_identity": _identity(phase=phase),
        "account": {"lots": []}, "decisions": [],
    }))
    return run_id, hashlib.sha256(path.read_bytes()).hexdigest()


def _production_input(tmp_path, inbox):
    app = tmp_path / "app-production.json"
    run_id, app_sha = _app_checkpoint(app)
    return build_intraday_review_input(
        trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
        paper_observation=_paper_checkpoint(), app_checkpoint=app,
        expected_app_run_id=run_id, expected_app_file_sha256=app_sha,
        phase="opening",
    )


def test_builds_private_authority_zero_input_with_separate_checkpoints(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live")
    paper = tmp_path / "paper.json"
    app = tmp_path / "app.json"
    paper.write_text(json.dumps({"date": "2026-12-15", "status": "observed",
                                 "account": {"positions": []}, "decisions": []}))
    app.write_text(json.dumps({"trade_date": "2026-12-15", "phase": "opening",
                               "status": "no_action", "account": {"lots": []},
                               "deferred_buy_plan_ids": ["original-plan"]}))
    value = build_intraday_review_input(
        trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
        paper_checkpoint=paper, app_checkpoint=app,
    )
    assert value["authority"] == 0
    assert value["checkpoints"]["paper"]["label"] == "paper"
    assert value["checkpoints"]["app"]["deferred_buy_plan_ids"] == ["original-plan"]
    assert value["instructions"]["no_direct_order_or_ledger_authority"] is True
    path = write_private_input(
        tmp_path / "private", value, private_boundary=tmp_path / "private"
    )
    assert json.loads(path.read_text()) == value
    assert write_private_input(
        tmp_path / "private", value, private_boundary=tmp_path / "private"
    ) == path


def test_claim_binding_and_replay_are_fail_closed(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live")
    with pytest.raises(ValueError, match="CLAIM_BINDING_CHANGED"):
        build_intraday_review_input(
            trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
            expected_snapshot_fingerprint="f" * 64,
        )
    replay_only = tmp_path / "replay"
    _write(replay_only, mode="replay")
    value = build_intraday_review_input(
        trade_date="2026-12-15", as_of=NOW, snapshot_root=replay_only,
    )
    assert value["morning_snapshot"]["status"] == "missing"
    assert value["morning_snapshot"]["mode"] == "live"


def test_checkpoint_date_mismatch_is_rejected(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live")
    app = tmp_path / "app.json"
    app.write_text(json.dumps({"trade_date": "2026-12-14", "status": "observed"}))
    with pytest.raises(ValueError, match="APP_CHECKPOINT_DATE_MISMATCH"):
        build_intraday_review_input(
            trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
            app_checkpoint=app,
        )


def test_reads_exact_producer_bound_paper_monitor_row_and_risk(tmp_path):
    journal = tmp_path / "output/live/decision_journal.jsonl"
    journal.parent.mkdir(parents=True)
    decision = {
        "run_id": "paper-current", "automation": "live_monitor",
        "market_date": "2026-12-15", "ts": (NOW - timedelta(seconds=30)).isoformat(),
        "deterministic": {"open_positions": 1}, "posture": {},
        "actions": [], "anomalies": [],
    }
    journal.write_text(json.dumps(decision, ensure_ascii=False) + "\n")
    risk_body = {"runtime": "paper", "book": "B",
                 "asof": (NOW - timedelta(seconds=30)).isoformat(),
                 "status": "NORMAL"}
    risk_sha = hashlib.sha256(json.dumps(
        risk_body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    risk_value = {**risk_body, "receipt_sha256": risk_sha}
    risk = (tmp_path / "output/live/kol_policy/account_risk/risk_receipts"
            / f"{risk_sha}.json")
    risk.parent.mkdir(parents=True)
    risk.write_text(json.dumps(risk_value))
    private = tmp_path / "private"
    receipt_path = write_paper_protective_receipt(
        repo_root=tmp_path, trade_date="2026-12-15", phase="opening",
        automation_identity=_identity(), started_at=NOW - timedelta(seconds=60),
        completed_at=NOW - timedelta(seconds=20), decision=decision,
        risk_receipt=risk_value, private_root=private,
    )
    value = read_paper_observation(
        tmp_path, trade_date="2026-12-15", as_of=NOW, phase="opening",
        automation_id="xiaocao-intraday-monitor", private_root=private,
        receipt_path=receipt_path, receipt_sha256=receipt_path.stem,
    )
    assert value["status"] == "attached"
    assert value["deterministic"]["open_positions"] == 1
    assert value["risk_receipt"]["status"] == "NORMAL"
    assert value["automation_identity"] == _identity()
    with pytest.raises(ValueError, match="EXACT_PATH_REQUIRED"):
        read_paper_observation(
            tmp_path, trade_date="2026-12-15", as_of=NOW, phase="opening",
            automation_id="xiaocao-intraday-monitor", private_root=private,
            receipt_path=private / "wrong.json", receipt_sha256=receipt_path.stem,
        )


def test_observation_requires_current_live_and_has_no_policy_or_execution_effect(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live", expires=NOW + timedelta(minutes=5))
    input_value = _production_input(tmp_path, inbox)
    runtime = {"status": "unchanged", "holding_effects": [], "risk_effects": [],
               "unexecuted_plan_effects": [], "reasons": ["No mapped code."]}
    assessment = {
        "schema_version": "xiaocao-intraday-morning-observation.v1", "authority": 0,
        "input_sha256": input_value["input_sha256"],
        "assessed_at": (NOW + timedelta(seconds=1)).isoformat(), "model_id": "test-model",
        "model_thread_id": "thread-1",
        "scope": "research_observer", "paper": runtime, "app": dict(runtime),
        "formal_policy_effect": "none", "execution_effect": "none", "gaps": [],
    }
    value = validate_observation(input_value, assessment, now=NOW + timedelta(seconds=1))
    path = write_observation(
        tmp_path / "private", input_value, value,
        private_boundary=tmp_path / "private",
    )
    assert json.loads(path.read_text())["formal_policy_effect"] == "none"
    bad = dict(assessment, formal_policy_effect="published")
    with pytest.raises(ValueError, match="SCHEMA_INVALID"):
        validate_observation(input_value, bad, now=NOW + timedelta(seconds=1))


def test_observation_cli_prints_bound_input_and_template(tmp_path, capsys, monkeypatch):
    from scripts import kol_intraday_morning_observation as cli

    inbox = tmp_path / "inbox"
    _write(inbox, mode="live", expires=NOW + timedelta(minutes=5))
    input_value = _production_input(tmp_path, inbox)
    path = write_private_input(
        tmp_path / "private", input_value, private_boundary=tmp_path / "private"
    )
    monkeypatch.setattr(cli, "DEFAULT_ROOT", tmp_path / "private")
    monkeypatch.setattr(
        cli, "load_private_input", lambda *_args, **_kwargs: input_value,
    )
    assert cli.main(["--input", str(path), "--print-template"]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["bound_input"]["morning_snapshot"]["views"]
    template = envelope["assessment_template"]
    assert template["input_sha256"] == input_value["input_sha256"]
    assert template["formal_policy_effect"] == "none"
    assert template["paper"]["status"] == "not_evaluable"


def test_production_phase_requires_both_completed_protective_inputs(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live")
    with pytest.raises(ValueError, match="PROTECTIVE_CHECKPOINTS_REQUIRED"):
        build_intraday_review_input(
            trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
            phase="opening",
        )
    paper = _paper_checkpoint()
    app = tmp_path / "app.json"
    run_id, app_sha = _app_checkpoint(app)
    value = build_intraday_review_input(
        trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
        paper_observation=paper, app_checkpoint=app, phase="opening",
        expected_app_run_id=run_id, expected_app_file_sha256=app_sha,
    )
    assert value["instructions"]["observation_only"] is True
    assert value["instructions"]["formal_review_eligible"] is False


def test_sparse_input_computes_next_consumer_and_expiry_eligibility(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live", expires=NOW + timedelta(minutes=5))
    paper = _paper_checkpoint(phase="sparse")
    app = tmp_path / "app.json"
    run_id, app_sha = _app_checkpoint(app, phase="sparse", status="observed")
    value = build_intraday_review_input(
        trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
        paper_observation=paper, app_checkpoint=app, phase="sparse",
        expected_app_run_id=run_id, expected_app_file_sha256=app_sha,
    )
    assert value["instructions"]["next_legal_policy_consumer"].endswith("10:55:00+08:00")
    assert value["instructions"]["observation_only"] is True


def test_production_rejects_previous_app_run_binding(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live")
    app = tmp_path / "app.json"
    _run_id, app_sha = _app_checkpoint(app)
    with pytest.raises(ValueError, match="RUN_BINDING_INVALID"):
        build_intraday_review_input(
            trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
            paper_observation=_paper_checkpoint(), app_checkpoint=app,
            expected_app_run_id="previous-run",
            expected_app_file_sha256=app_sha, phase="opening",
        )


def test_observation_rejects_tampered_input_and_backdated_clock(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live", expires=NOW + timedelta(minutes=5))
    input_value = _production_input(tmp_path, inbox)
    runtime = {"status": "unchanged", "holding_effects": [], "risk_effects": [],
               "unexecuted_plan_effects": [], "reasons": []}
    assessment = {
        "schema_version": "xiaocao-intraday-morning-observation.v1", "authority": 0,
        "input_sha256": input_value["input_sha256"], "assessed_at": NOW.isoformat(),
        "model_id": "test", "scope": "research_observer", "paper": runtime,
        "model_thread_id": "thread-1",
        "app": dict(runtime), "formal_policy_effect": "none", "execution_effect": "none",
        "gaps": [],
    }
    tampered = json.loads(json.dumps(input_value))
    tampered["instructions"]["observation_only"] = False
    with pytest.raises(ValueError, match="INPUT_HASH_INVALID"):
        validate_observation(tampered, assessment, now=NOW)
    with pytest.raises(ValueError, match="TIME_INVALID"):
        validate_observation(
            input_value, assessment, now=NOW + timedelta(seconds=121)
        )


def test_private_writers_reject_non_private_roots(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live")
    input_value = build_intraday_review_input(
        trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
    )
    with pytest.raises(ValueError, match="PRIVATE_ROOT_REQUIRED"):
        write_private_input(tmp_path / "public", input_value,
                            private_boundary=tmp_path / "private")


def test_production_rejects_unauthorized_phase_and_stale_or_incomplete_checkpoints(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live")
    with pytest.raises(ValueError, match="PHASE_NOT_AUTHORIZED"):
        build_intraday_review_input(
            trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
            phase="closing",
        )
    app = tmp_path / "app.json"
    _app_checkpoint(app)
    incomplete = _paper_checkpoint()
    incomplete["risk_status"] = "stale"
    with pytest.raises(ValueError, match="PROTECTIVE_CHECKPOINTS_REQUIRED"):
        build_intraday_review_input(
            trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
            paper_observation={**incomplete, "status": "incomplete"},
            app_checkpoint=app, phase="opening",
        )
    _app_checkpoint(app)
    payload = json.loads(app.read_text())
    old = NOW - timedelta(minutes=6)
    payload["run_id"] = f"2026-12-15-opening-{old.strftime('%Y%m%dT%H%M%S%f%z')}-123"
    app.write_text(json.dumps(payload))
    app_sha = hashlib.sha256(app.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="APP_PROTECTIVE_CHECKPOINT_STALE"):
        build_intraday_review_input(
            trade_date="2026-12-15", as_of=NOW, snapshot_root=inbox,
            paper_observation=_paper_checkpoint(), app_checkpoint=app,
            phase="opening",
            expected_app_run_id=payload["run_id"],
            expected_app_file_sha256=app_sha,
        )


def test_private_input_loader_requires_canonical_content_addressed_path(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live", expires=NOW + timedelta(minutes=5))
    value = _production_input(tmp_path, inbox)
    private = tmp_path / "private"
    path = write_private_input(private, value, private_boundary=private)
    assert load_private_input(path, root=private, now=NOW) == value
    copied = tmp_path / "copied.json"
    copied.write_bytes(path.read_bytes())
    with pytest.raises(ValueError, match="PRIVATE_INPUT_REQUIRED"):
        load_private_input(copied, root=private, now=NOW)
    with pytest.raises(ValueError, match="CHECKPOINT_STALE"):
        load_private_input(
            path, root=private, now=NOW + timedelta(seconds=301),
        )


def test_observation_rejects_placeholder_model_identity(tmp_path):
    inbox = tmp_path / "inbox"
    _write(inbox, mode="live", expires=NOW + timedelta(minutes=5))
    input_value = _production_input(tmp_path, inbox)
    runtime = {"status": "unchanged", "holding_effects": [], "risk_effects": [],
               "unexecuted_plan_effects": [], "reasons": []}
    assessment = {
        "schema_version": "xiaocao-intraday-morning-observation.v1", "authority": 0,
        "input_sha256": input_value["input_sha256"], "assessed_at": NOW.isoformat(),
        "model_id": "REPLACE_WITH_ACTUAL_MODEL",
        "model_thread_id": "REPLACE_WITH_ACTUAL_THREAD", "scope": "research_observer",
        "paper": runtime, "app": dict(runtime), "formal_policy_effect": "none",
        "execution_effect": "none", "gaps": [],
    }
    with pytest.raises(ValueError, match="SCHEMA_INVALID"):
        validate_observation(input_value, assessment, now=NOW)
