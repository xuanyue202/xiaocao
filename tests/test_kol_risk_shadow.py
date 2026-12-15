from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from pathlib import Path

import pytest

from xiaocao.research.kol_risk_shadow import (
    canonical, evaluate, evidence_ref, validated_owned_trade_entries, write_once,
)


def _manifest(tmp_path: Path, status: str = "admitted") -> dict:
    evidence = tmp_path / "sealed.json"
    evidence.write_text('{"sealed":true}\n', encoding="utf-8")
    signal = {
        "status": status, "decision": "veto_new_buy" if status == "admitted" else "none",
        "scope": "code", "applicable_codes": ["000001.XSHE"],
        "before_submit": status == "admitted",
        "observed_at": "2026-12-15T09:24:00+08:00",
        "received_at": "2026-12-15T09:24:10+08:00",
        "acked_at": "2026-12-15T09:24:11+08:00",
        "available_at": "2026-12-15T09:24:30+08:00",
        "review_cutoff": "2026-12-15T09:25:00+08:00",
        "expires_at": "2026-12-15T09:29:00+08:00",
        "time_evidence_mode": "live_actual",
        "evidence_refs": [evidence_ref(evidence)], "gaps": [],
    }
    event = {
        "event_id": "2026-12-15:000001.XSHE", "day": "2026-12-15",
        "exit_day": "2026-12-16", "code": "000001.XSHE",
        "planned_shares": 300, "actual_filled_shares": 300, "lot_size": 100,
        "entry_price": "10.00", "exit_price": "9.00", "buy_fee_cny": "0.30",
        "sell_fee_cny": "0.27", "fee_basis": "estimated_plan_rate",
        "actual_fill_refs": [evidence_ref(evidence)],
        "realized_slices": [{"exit_day": "2026-12-16", "shares": 300,
                             "exit_notional_cny": "2700.00", "sell_fee_cny": "0.27"}],
        "signal": signal,
    }
    value = {
        "schema_version": "xiaocao-kol-risk-shadow-manifest.v1", "authority": 0,
        "experiment_id": "test", "scope": "historical_sensitivity",
        "initial_equity_cny": "10000.00", "coverage_days": ["2026-12-15"],
        "coverage_records": [{"day": "2026-12-15", "status": "matched_closed_lot"}],
        "events": [event],
    }
    value["manifest_sha256"] = hashlib.sha256(canonical(value)).hexdigest()
    return value


def test_admitted_signal_vetoes_b_and_halves_c_with_cash_left(tmp_path):
    report = evaluate(_manifest(tmp_path))
    event = report["events"][0]
    assert event["arms"]["A"]["shares"] == 300
    assert event["arms"]["B"]["shares"] == 0
    assert event["arms"]["C"]["shares"] == 100
    assert report["summary"]["B"]["avoided_loss_cny"] == "300.57"
    assert report["constraints"]["production_mutations"] == 0


@pytest.mark.parametrize("status", ["no_trigger", "expired", "late", "conflict", "missing"])
def test_non_admitted_signal_preserves_all_three_arms(tmp_path, status):
    report = evaluate(_manifest(tmp_path, status))
    assert {report["events"][0]["arms"][arm]["shares"] for arm in ("A", "B", "C")} == {300}


def test_admitted_signal_rejects_late_or_tampered_evidence(tmp_path):
    value = _manifest(tmp_path)
    value["events"][0]["signal"]["available_at"] = "2026-12-15T09:25:01+08:00"
    value["manifest_sha256"] = hashlib.sha256(canonical({k: v for k, v in value.items() if k != "manifest_sha256"})).hexdigest()
    with pytest.raises(ValueError, match="TIME_INVALID"):
        evaluate(value)
    value = _manifest(tmp_path)
    Path(value["events"][0]["actual_fill_refs"][0]["path"]).write_text("changed")
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        evaluate(value)


def test_rerun_is_idempotent_and_conflict_is_refused(tmp_path):
    report = evaluate(_manifest(tmp_path))
    target = tmp_path / "report.json"
    assert write_once(target, report) == write_once(target, report)
    with pytest.raises(ValueError, match="OUTPUT_CONFLICT"):
        write_once(target, {"different": True})


def test_duplicate_event_is_rejected_and_same_day_drawdown_is_order_independent(tmp_path):
    value = _manifest(tmp_path, "no_trigger")
    value["events"].append(json.loads(json.dumps(value["events"][0])))
    value["manifest_sha256"] = hashlib.sha256(canonical(
        {k: v for k, v in value.items() if k != "manifest_sha256"})).hexdigest()
    with pytest.raises(ValueError, match="DUPLICATE_EVENT_ID"):
        evaluate(value)

    first = _manifest(tmp_path, "no_trigger")
    gain = json.loads(json.dumps(first["events"][0]))
    gain.update(event_id="gain", entry_price="9.00", exit_price="10.00",
                buy_fee_cny="0", sell_fee_cny="0",
                realized_slices=[{"exit_day": "2026-12-16", "shares": 300,
                                  "exit_notional_cny": "3000.00", "sell_fee_cny": "0"}])
    loss = json.loads(json.dumps(first["events"][0]))
    loss.update(event_id="loss", entry_price="10.00", exit_price="9.00",
                buy_fee_cny="0", sell_fee_cny="0",
                realized_slices=[{"exit_day": "2026-12-16", "shares": 300,
                                  "exit_notional_cny": "2700.00", "sell_fee_cny": "0"}])
    reports = []
    for events in ([gain, loss], [loss, gain]):
        candidate = {**first, "events": events}
        candidate["manifest_sha256"] = hashlib.sha256(canonical(
            {k: v for k, v in candidate.items() if k != "manifest_sha256"})).hexdigest()
        reports.append(evaluate(candidate))
    assert reports[0]["summary"]["A"]["max_drawdown_pct"] == "0.000000"
    assert reports[0]["summary"]["A"] == reports[1]["summary"]["A"]


@pytest.mark.parametrize("initial", ["0", "-1"])
def test_nonpositive_initial_equity_is_rejected(tmp_path, initial):
    value = _manifest(tmp_path)
    value["initial_equity_cny"] = initial
    value["manifest_sha256"] = hashlib.sha256(canonical(
        {key: item for key, item in value.items() if key != "manifest_sha256"})).hexdigest()
    with pytest.raises(ValueError, match="INITIAL_EQUITY_INVALID"):
        evaluate(value)


def test_validated_trade_entries_rejects_journal_not_bound_to_owned_source(
        tmp_path, monkeypatch):
    from xiaocao.live import book_b_accounting

    (tmp_path / book_b_accounting.DATABASE).touch()
    expected = {"source_id": "fill:one", "kind": "BUY", "lines": {"cash": -1, "pnl": 1}}
    forged = {**expected, "lines": {"cash": -2, "pnl": 2}, "entry_hash": "e" * 64}
    monkeypatch.setattr(book_b_accounting, "replay_owned",
                        lambda root: SimpleNamespace(entries=[expected]))
    monkeypatch.setattr(book_b_accounting, "_entries", lambda db: [forged])
    with pytest.raises(ValueError, match="OWNED_TRADE_BINDING_INVALID"):
        validated_owned_trade_entries(tmp_path)


def test_partial_exits_preserve_each_realization_day(tmp_path):
    value = _manifest(tmp_path, "no_trigger")
    event = value["events"][0]
    event.update(
        exit_day="2026-12-17", exit_price="9.5", sell_fee_cny="0.27",
        realized_slices=[
            {"exit_day": "2026-12-16", "shares": 100,
             "exit_notional_cny": "900.00", "sell_fee_cny": "0.09"},
            {"exit_day": "2026-12-17", "shares": 200,
             "exit_notional_cny": "1950.00", "sell_fee_cny": "0.18"},
        ],
    )
    value["manifest_sha256"] = hashlib.sha256(canonical(
        {key: item for key, item in value.items() if key != "manifest_sha256"})).hexdigest()
    report = evaluate(value)
    marks = report["summary"]["A"]["daily_closed_lot_marks"]
    assert [row["day"] for row in marks] == ["2026-12-16", "2026-12-17"]
    assert sum(float(row["net_pnl_cny"]) for row in marks) == float(
        report["events"][0]["arms"]["A"]["net_pnl_cny"])
