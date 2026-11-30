import copy
import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest

from xiaocao.research import mode_cash_guard_runs as publisher

ROOT = Path(__file__).resolve().parents[1]
REGISTERED = json.loads((ROOT / "docs/research/2026-11-30-mode-cash.json").read_bytes())
DECISION = dt.date.fromisoformat(REGISTERED["decision_date"])
FOLDER = Path("output/research/runs") / ("mode-cash-forward-" + DECISION.isoformat())


@pytest.fixture(autouse=True)
def decision_clock(monkeypatch):
    monkeypatch.setattr(publisher, "_market_today", lambda: DECISION)


def inputs(root):
    (root / "scripts").mkdir()
    (root / "scripts/research_run.py").symlink_to(ROOT / "scripts/research_run.py")
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2027-01-04",
            "2027-01-05", "2027-01-06", "2027-01-07"]
    lots = {d + "/000001.XSHE": {"date": d, "exit_date": (dt.date.fromisoformat(d) + dt.timedelta(days=1)).isoformat(),
                                 "original_ticket_cost_cents": {"normal": 100000, "stress": 100500}}
            for d in days}
    def arm(net):
        return {"open_shares": {}, "lot_contribution_cents": {k: net for k in lots}}
    return {"lots": lots, "as_of": DECISION.isoformat(), "status": "observed", "source_sha256": {"source": "a" * 64},
            "costs": {cost: {"original": arm(-500)} for cost in publisher.COSTS},
            "post_registration": {"registered_day": REGISTERED["registered_at"][:10],
                                  "costs": {cost: {"mode_cash": arm(0)} for cost in publisher.COSTS}}}


def test_actual_harness_both_costs_and_content_bound_single_decision(tmp_path, monkeypatch):
    report = inputs(tmp_path)
    monkeypatch.setattr(publisher, "_market_today", lambda: DECISION - dt.timedelta(days=1))
    with pytest.raises(ValueError, match="original Shanghai decision date"):
        publisher.prepare(tmp_path, DECISION, report, REGISTERED)
    assert not (tmp_path / FOLDER).exists()
    monkeypatch.setattr(publisher, "_market_today", lambda: DECISION)
    data = publisher.prepare(tmp_path, DECISION, report, REGISTERED)
    assert len(data) == 7
    pair = json.loads(data[str(FOLDER / "pair.json")])
    for cost in publisher.COSTS:
        path = FOLDER / cost
        manifest = json.loads(data[str(path / "manifest.json")])
        trades = [json.loads(s) for s in data[str(path / "trades.jsonl")].splitlines()]
        assert len(trades) == len(report["lots"])
        assert trades[0]["base_ret"] == -500 / report["lots"][trades[0]["lot_id"]]["original_ticket_cost_cents"][cost]
        assert manifest["parameters"] == {"n_tried": 3, "min_days": 8, "alpha": .05, "cache_only": True}
        assert manifest["ledger_entry"] is None
        assert manifest["artifacts"]["trades"] == str(path / "trades.jsonl")
        assert all((tmp_path / p).is_file() for p in manifest["artifacts"].values() if p != manifest["artifacts"]["run_dir"])
        assert hashlib.sha256(data[str(path / "verdict.json")]).hexdigest() == pair["files"][cost + "/verdict.json"]
    monkeypatch.setattr(publisher, "_write_one", lambda *a: pytest.fail("duplicate formal run"))
    assert publisher.prepare(tmp_path, DECISION, report, REGISTERED) == data
    assert publisher.prepare(tmp_path, DECISION + dt.timedelta(days=7), report, REGISTERED) == {}
    altered = copy.deepcopy(report)
    altered["source_sha256"]["source"] = "b" * 64
    with pytest.raises(ValueError, match="identity changed"):
        publisher.prepare(tmp_path, DECISION, altered, REGISTERED)
    (tmp_path / FOLDER / "stress/verdict.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="digest mismatch"):
        publisher.prepare(tmp_path, DECISION, report, REGISTERED)


def test_interrupted_second_cost_never_publishes_partial_pair(tmp_path, monkeypatch):
    report = inputs(tmp_path)
    original = publisher._write_one
    def fail_after_first(root, stage, folder, cost, reg, rows):
        if cost == "stress":
            raise OSError("simulated storage failure")
        original(root, stage, folder, cost, reg, rows)
    monkeypatch.setattr(publisher, "_write_one", fail_after_first)
    with pytest.raises(ValueError, match="fixed guard evidence gap"):
        publisher.prepare(tmp_path, DECISION, report, REGISTERED)
    assert not (tmp_path / FOLDER).exists()
    monkeypatch.setattr(publisher, "_write_one", original)
    assert len(publisher.prepare(tmp_path, DECISION, report, REGISTERED)) == 7
    assert publisher.prepare(tmp_path, DECISION, {**report, "status": "evidence_gap"}, REGISTERED) == {}
