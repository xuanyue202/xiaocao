from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from scripts import research_kol_risk_shadow_daily as daily
from tests.test_morning_snapshot import _write


DAY = "2026-12-15"
CODE = "000001.XSHE"


def _write_original_request(tmp_path: Path, *, candidates: list[dict] | None = None) -> Path:
    body = {
        "trade_date": DAY, "account_facts": {"settled_nav": 10000.0},
        "candidates": candidates or [
            {"code": CODE, "mode": "高开标杆起爆", "open_pct_change": 6.0}],
    }
    identifier = daily._digest(body)
    request = {**body, "request_id": identifier, "request_sha256": identifier}
    path = tmp_path / f"{identifier}.request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return path


def _trade_rows() -> list[dict]:
    lot = f"book-b:{DAY}:{CODE}:BUY"
    return [
        {"source_id": "fill:a", "entry_hash": "a" * 64, "kind": "BUY", "lot_id": lot,
         "shares": 200, "intent_sha256": "p" * 64, "fee_cents": 20,
         "fee_basis": "estimated_plan_rate", "source": {
             "fill_notional": "2000.00", "fill_price": 10.0, "trade_date": DAY}},
        {"source_id": "fill:b", "entry_hash": "b" * 64, "kind": "SELL", "lot_id": lot,
         "shares": 200, "intent_sha256": "q" * 64, "fee_cents": 18,
         "fee_basis": "estimated_plan_rate", "source": {
             "fill_notional": "1800.00", "fill_price": 9.0, "trade_date": "2026-12-16"}},
    ]


def _adjudication(codes: list[str]) -> dict:
    value = {"baseline_codes": codes}
    value["receipt_sha256"] = daily._digest(value)
    return value


def _bind_run(run: dict, request_path: Path, codes: list[str]) -> dict:
    request = json.loads(request_path.read_text())
    rendezvous = run["review_rendezvous"]
    rendezvous.update(request_id=request["request_id"], request_sha256=request["request_sha256"])
    return {**run, "trade_date": DAY, "strategy_adjudication": _adjudication(codes)}


def test_daily_post_close_replay_binds_0927_view_before_0930_fill(tmp_path, monkeypatch):
    execution = tmp_path / "execution"
    runs = execution / "runs"
    runs.mkdir(parents=True)
    request_path = _write_original_request(tmp_path)
    run = _bind_run({
        "trade_date": DAY,
        "review_rendezvous": {"request_path": str(request_path),
                              "review_wait_until": DAY + "T09:27:30+08:00"},
        "submission_observations": [{"counter_acceptance_proven_at": DAY + "T09:30:05+08:00"}],
    }, request_path, [CODE])
    (runs / f"{DAY}.json").write_text(json.dumps(run))
    intents = execution / "plan_intents"
    intents.mkdir()
    (intents / "plan.json").write_text(json.dumps({
        "schema_version": 1, "plan_id": f"book-b:{DAY}:{CODE}:BUY",
        "plan_hash": "p" * 64, "plan": {"shares": 200}}))
    inbox = tmp_path / "inbox"
    observed = datetime.fromisoformat(DAY + "T09:26:00+08:00")
    current = _write(inbox, mode="live", observed=observed,
                     expires=observed + timedelta(minutes=5), view="明确不追高")
    revisions = current.parent / "revisions"
    revisions.mkdir()
    (revisions / "00000001-live.json").write_bytes(current.read_bytes())
    monkeypatch.setattr(daily, "EXEC", execution)
    monkeypatch.setattr(daily, "validated_owned_trade_entries",
                        lambda root: (_trade_rows(), "f" * 64))
    output = tmp_path / "shadow"
    prepared = daily.prepare(DAY, output, inbox)
    assert prepared["status"] == "model_required"
    packet = json.loads(Path(prepared["request_path"]).read_text())
    assert packet["decision_as_of"] == DAY + "T09:27:30+08:00"
    assert "09:30" not in json.dumps(packet)
    response = {
        "schema_version": "xiaocao-kol-risk-shadow-response.v1", "authority": 0,
        "request_sha256": packet["request_sha256"], "model_id": "gpt-6-sol",
        "model_thread_id": "shadow-test", "assessed_at": DAY + "T15:20:00+08:00",
        "decisions": [{"code": CODE, "action": "veto_new_buy",
                       "reason": "明确不追高适用于该高开候选", "view_ids": ["1"]}],
        "gaps": [],
    }
    response_path = tmp_path / "response.json"
    response_path.write_text(json.dumps(response, ensure_ascii=False))
    recorded = daily.record(Path(prepared["request_path"]), response_path, output)
    assert recorded["status"] == "recorded"
    refreshed = daily.refresh(output)
    report = json.loads(Path(refreshed["report_path"]).read_text())
    event = report["events"][0]
    assert event["arms"]["A"]["shares"] == 200
    assert event["arms"]["B"]["shares"] == 0
    assert event["arms"]["C"]["shares"] == 100
    assert report["constraints"] == {
        "production_mutations": 0, "orders": 0, "notifications": 0,
        "replacement_buys": 0, "future_information_in_signal": False,
        "remaining_cash_reallocated": False,
    }
    second = {**response, "model_thread_id": "shadow-test-2",
              "decisions": [{"code": CODE, "action": "keep",
                             "reason": "不否决", "view_ids": []}]}
    second_path = tmp_path / "response-2.json"
    second_path.write_text(json.dumps(second, ensure_ascii=False))
    daily.record(Path(prepared["request_path"]), second_path, output)
    conflicted = daily.refresh(output)
    conflict_report = json.loads(Path(conflicted["report_path"]).read_text())
    assert conflict_report["event_count"] == 0
    assert conflict_report["coverage_records"][0]["status"] == "signal_conflict"
    assert conflict_report["summary"]["A"]["measurement_status"] == "not_evaluated_no_closed_lot"
    tampered = json.loads(Path(recorded["signal_path"]).read_text())
    tampered["model_id"] = "tampered"
    Path(recorded["signal_path"]).write_text(json.dumps(tampered))
    with pytest.raises(ValueError, match="SIGNAL_INVALID"):
        daily.refresh(output)
    old_path = Path(recorded["signal_path"])
    old_path.unlink()
    tampered["signal_sha256"] = daily._digest(
        {key: value for key, value in tampered.items() if key != "signal_sha256"})
    rebound_path = old_path.with_name(f"signal-{tampered['signal_sha256']}.json")
    rebound_path.write_text(json.dumps(tampered))
    with pytest.raises(ValueError, match="SIGNAL_BINDING_INVALID"):
        daily.refresh(output)


def test_prepare_uses_actual_review_completion_not_later_nominal_deadline(tmp_path, monkeypatch):
    execution = tmp_path / "execution"
    (execution / "runs").mkdir(parents=True)
    request_path = _write_original_request(tmp_path)
    run = _bind_run({
        "review_rendezvous": {"request_path": str(request_path),
                              "completed_at": DAY + "T09:26:05+08:00",
                              "review_wait_until": DAY + "T09:27:30+08:00"},
        "submission_observations": [],
    }, request_path, [CODE])
    (execution / "runs" / f"{DAY}.json").write_text(json.dumps(run))
    inbox = tmp_path / "inbox"
    current = _write(inbox, mode="live",
                     observed=datetime.fromisoformat(DAY + "T09:26:10+08:00"),
                     expires=datetime.fromisoformat(DAY + "T09:31:10+08:00"))
    revisions = current.parent / "revisions"
    revisions.mkdir()
    (revisions / "00000001-late.json").write_bytes(current.read_bytes())
    monkeypatch.setattr(daily, "EXEC", execution)
    result = daily.prepare(DAY, tmp_path / "shadow", inbox)
    assert result["status"] == "no_model"
    receipt = json.loads(Path(result["path"]).read_text())
    assert receipt["cutoff"] == DAY + "T09:26:05+08:00"
    assert receipt["reason"] == "NO_POINT_IN_TIME_LIVE_REVISION"
    refreshed = daily.refresh(tmp_path / "shadow")
    report = json.loads(Path(refreshed["report_path"]).read_text())
    assert report["coverage_days"] == [DAY]
    assert report["coverage_records"][0]["status"] == "gap"
    assert report["summary"]["A"]["cumulative_return_pct"] is None


def test_prepare_caps_cutoff_at_submit_not_later_acceptance(tmp_path, monkeypatch):
    execution = tmp_path / "execution"
    (execution / "runs").mkdir(parents=True)
    request_path = _write_original_request(tmp_path)
    run = _bind_run({
        "review_rendezvous": {"request_path": str(request_path),
                              "completed_at": DAY + "T09:27:00+08:00",
                              "review_wait_until": DAY + "T09:27:30+08:00"},
        "submission_observations": [{"submitted_at": DAY + "T09:26:40+08:00",
                                     "counter_acceptance_proven_at": DAY + "T09:27:20+08:00"}],
    }, request_path, [CODE])
    (execution / "runs" / f"{DAY}.json").write_text(json.dumps(run))
    inbox = tmp_path / "inbox"
    current = _write(inbox, mode="live",
                     observed=datetime.fromisoformat(DAY + "T09:26:50+08:00"),
                     expires=datetime.fromisoformat(DAY + "T09:31:50+08:00"))
    revisions = current.parent / "revisions"
    revisions.mkdir()
    (revisions / "00000001-after-submit.json").write_bytes(current.read_bytes())
    monkeypatch.setattr(daily, "EXEC", execution)
    result = daily.prepare(DAY, tmp_path / "shadow", inbox)
    receipt = json.loads(Path(result["path"]).read_text())
    assert receipt["cutoff"] == DAY + "T09:26:40+08:00"
    assert receipt["reason"] == "NO_POINT_IN_TIME_LIVE_REVISION"


def test_prepare_rejects_tampered_original_request_and_missing_candidate(tmp_path, monkeypatch):
    execution = tmp_path / "execution"
    (execution / "runs").mkdir(parents=True)
    request_path = _write_original_request(tmp_path)
    run = _bind_run({"review_rendezvous": {"request_path": str(request_path),
                                           "completed_at": DAY + "T09:26:00+08:00"},
                     "submission_observations": []}, request_path, ["000002.XSHE"])
    (execution / "runs" / f"{DAY}.json").write_text(json.dumps(run))
    monkeypatch.setattr(daily, "EXEC", execution)
    with pytest.raises(ValueError, match="CANDIDATE_COVERAGE_INVALID"):
        daily.prepare(DAY, tmp_path / "shadow", tmp_path / "inbox")
    request = json.loads(request_path.read_text())
    request["account_facts"]["settled_nav"] = 9999
    request_path.write_text(json.dumps(request))
    with pytest.raises(ValueError, match="ORIGINAL_REQUEST_HASH_INVALID"):
        daily.prepare(DAY, tmp_path / "shadow", tmp_path / "inbox")


def test_prepare_rejects_original_request_from_wrong_day(tmp_path, monkeypatch):
    execution = tmp_path / "execution"
    (execution / "runs").mkdir(parents=True)
    body = {"trade_date": "2026-12-14", "account_facts": {"settled_nav": 10000.0},
            "candidates": [{"code": CODE}]}
    identifier = daily._digest(body)
    request_path = tmp_path / f"{identifier}.request.json"
    request_path.write_text(json.dumps({**body, "request_id": identifier,
                                        "request_sha256": identifier}))
    run = _bind_run({"review_rendezvous": {"request_path": str(request_path),
                                           "completed_at": DAY + "T09:26:00+08:00"},
                     "submission_observations": []}, request_path, [CODE])
    (execution / "runs" / f"{DAY}.json").write_text(json.dumps(run))
    monkeypatch.setattr(daily, "EXEC", execution)
    with pytest.raises(ValueError, match="ORIGINAL_REQUEST_HASH_INVALID"):
        daily.prepare(DAY, tmp_path / "shadow", tmp_path / "inbox")


def test_all_no_model_branches_persist_coverage(tmp_path, monkeypatch):
    execution = tmp_path / "execution"
    (execution / "runs").mkdir(parents=True)
    missing = {"trade_date": DAY, "review_rendezvous": {
        "request_path": str(tmp_path / "missing.request.json")}}
    (execution / "runs" / f"{DAY}.json").write_text(json.dumps(missing))
    monkeypatch.setattr(daily, "EXEC", execution)
    output = tmp_path / "shadow"
    result = daily.prepare(DAY, output, tmp_path / "inbox")
    assert result["reason"] == "ORIGINAL_REVIEW_REQUEST_MISSING"
    assert Path(result["path"]).is_file()
    refreshed = daily.refresh(output)
    assert refreshed["status"] == "coverage_gap"
    coverage = json.loads(Path(refreshed["coverage_path"]).read_text())
    assert coverage["coverage_days"] == [DAY]
    run_path = execution / "runs" / f"{DAY}.json"
    original_run = run_path.read_bytes()
    run_path.write_text(json.dumps({**missing, "trade_date": "2026-12-14"}))
    with pytest.raises(ValueError, match="EVIDENCE_HASH_MISMATCH"):
        daily.refresh(output)
    run_path.write_bytes(original_run)

    other_day = "2026-12-16"
    request_path = _write_original_request(tmp_path)
    request = json.loads(request_path.read_text())
    request["trade_date"] = other_day
    unsigned = {key: value for key, value in request.items()
                if key not in {"request_id", "request_sha256"}}
    identifier = daily._digest(unsigned)
    request.update(request_id=identifier, request_sha256=identifier)
    other_request = tmp_path / f"{identifier}.request.json"
    other_request.write_text(json.dumps(request))
    run = {"trade_date": other_day, "review_rendezvous": {
        "request_path": str(other_request), "request_id": identifier,
        "request_sha256": identifier}, "submission_observations": [],
        "strategy_adjudication": _adjudication([])}
    (execution / "runs" / f"{other_day}.json").write_text(json.dumps(run))
    result = daily.prepare(other_day, output, tmp_path / "inbox")
    assert result["reason"] == "ORIGINAL_REVIEW_CUTOFF_MISSING"
    assert Path(result["path"]).is_file()


def test_record_rejects_duplicate_code_decisions(tmp_path):
    request = {
        "schema_version": "xiaocao-kol-risk-shadow-request.v1", "authority": 0,
        "day": DAY, "decision_as_of": DAY + "T09:26:00+08:00",
        "baseline_codes": [CODE, "000002.XSHE"],
        "morning_snapshot": {"views": [{"topic": "t"}]},
    }
    request["request_sha256"] = daily._digest(request)
    request_path = tmp_path / f"request-{request['request_sha256']}.json"
    request_path.write_text(json.dumps(request))
    response = {
        "schema_version": "xiaocao-kol-risk-shadow-response.v1", "authority": 0,
        "request_sha256": request["request_sha256"], "model_id": "model",
        "model_thread_id": "thread", "assessed_at": DAY + "T15:00:00+08:00",
        "decisions": [
            {"code": CODE, "action": "keep", "reason": "a", "view_ids": []},
            {"code": CODE, "action": "keep", "reason": "b", "view_ids": []},
        ], "gaps": [],
    }
    response_path = tmp_path / "response.json"
    response_path.write_text(json.dumps(response))
    with pytest.raises(ValueError, match="COVERAGE_INVALID"):
        daily.record(request_path, response_path, tmp_path / "shadow")
    copied = tmp_path / "copied-request.json"
    copied.write_bytes(request_path.read_bytes())
    with pytest.raises(ValueError, match="REQUEST_HASH_INVALID"):
        daily.record(copied, response_path, tmp_path / "shadow")


def test_closed_lot_aggregates_partial_fills_and_exact_notionals(tmp_path, monkeypatch):
    execution = tmp_path / "execution"
    intents = execution / "plan_intents"
    intents.mkdir(parents=True)
    lot_id = f"book-b:{DAY}:{CODE}:BUY"
    (intents / "plan.json").write_text(json.dumps({
        "plan_id": lot_id, "plan_hash": "p" * 64, "plan": {"shares": 300}}))
    rows = [
        {"entry_hash": "1" * 64, "kind": "BUY", "lot_id": lot_id, "shares": 100,
         "intent_sha256": "p" * 64, "fee_cents": 10, "fee_basis": "estimated_plan_rate",
         "source": {"fill_notional": "1000.00", "trade_date": DAY}},
        {"entry_hash": "2" * 64, "kind": "BUY", "lot_id": lot_id, "shares": 200,
         "intent_sha256": "p" * 64, "fee_cents": 20, "fee_basis": "estimated_plan_rate",
         "source": {"fill_notional": "2020.00", "trade_date": DAY}},
        {"entry_hash": "3" * 64, "kind": "SELL", "lot_id": lot_id, "shares": 100,
         "intent_sha256": "s" * 64, "fee_cents": 9, "fee_basis": "estimated_plan_rate",
         "source": {"fill_notional": "950.00", "trade_date": "2026-12-16"}},
        {"entry_hash": "4" * 64, "kind": "SELL", "lot_id": lot_id, "shares": 200,
         "intent_sha256": "t" * 64, "fee_cents": 18, "fee_basis": "estimated_plan_rate",
         "source": {"fill_notional": "1920.00", "trade_date": "2026-12-17"}},
    ]
    monkeypatch.setattr(daily, "EXEC", execution)
    state = daily._lot_evidence(rows, "f" * 64, DAY, CODE)
    assert state["status"] == "closed"
    lot = state["lot"]
    assert lot["buy"]["shares"] == lot["sell"]["shares"] == 300
    assert lot["buy"]["source"]["fill_price"] == "10.06666666666666666666666667"
    assert lot["sell"]["source"]["fill_notional"] == "2870.00"
    assert lot["sell"]["source"]["trade_date"] == "2026-12-17"
    assert [row["exit_day"] for row in lot["realized_slices"]] == ["2026-12-16", "2026-12-17"]
    (intents / "plan.json").unlink()
    assert daily._lot_evidence(rows, "f" * 64, DAY, CODE)["status"] == "invalid"


def test_cli_output_root_is_private_only(tmp_path):
    with pytest.raises(ValueError, match="PRIVATE_OUTPUT_ROOT_REQUIRED"):
        daily._require_cli_output_root(tmp_path)
