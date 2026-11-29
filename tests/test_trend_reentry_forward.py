"""Paired Paper T accounting and evidence regression checks."""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_trend_reentry_forward as study  # noqa: E402


def ticket(side, day, reason=None):
    return {
        "code": "000001.XSHE",
        "date": day,
        "side": side,
        "reason": reason,
        "shares": 100,
        "price": 10,
        "gross_notional": 1000,
        "fee": 0.10,
    }


def test_only_own_stop_delays_reentry_for_two_subsequent_sessions():
    start = {"cash": 100, "holdings": [{"code": "000001.XSHE", "shares": 100}]}
    arm = study.cash_account(start)
    study.step(arm, ticket("SELL", "2026-11-27", "TREND_TRAIL_STOP"), 1, True)
    cash_after_sale = arm["cash"]
    for session, date in [(1, "2026-11-27"), (2, "2026-11-30"), (3, "2026-12-01")]:
        study.step(arm, ticket("BUY", date), session, True)
        assert arm["cash"] == cash_after_sale
        assert arm["shares"] == {}
    study.step(arm, ticket("SELL", "2026-12-01", "TREND_TRAIL_STOP"), 3, True)
    study.step(arm, ticket("BUY", "2026-12-02"), 4, True)
    assert arm["shares"] == {"000001.XSHE": 100}
    assert arm["cash"] == study.m(99.80)
    assert len({(r["stop_day"], r["code"]) for r in arm["skips"]}) == 1


def test_market_value_matches_share_count_and_close_before_stress_mark():
    position = {
        "code": "000001.XSHE",
        "shares": 100,
        "book": "T",
        "entry_date": "2026-11-20",
        "cost": 1000,
        "latest_price": 10,
        "latest_time": "2026-11-27 15:00:00:000",
        "market_value": 1000,
        "liquidation_value_after_fee": 999.90,
    }
    snapshot = {
        "book": "T",
        "date": "2026-11-27",
        "ts": "2026-11-27T15:02:00+08:00",
        "cash": 60,
        "initial_capital": 1060,
        "total_equity_after_exit_fee": 1059.90,
        "unrealized_pnl_after_fee": -0.10,
        "realized_pnl": 0,
        "market_value": 1000,
        "liquidation_value_after_fee": 999.90,
        "open_positions": 1,
        "holdings": [position],
    }
    snapshot = study.closing([snapshot], snapshot["date"])
    arm = study.cash_account(snapshot)
    assert study.value(arm, snapshot)["stress_equity"] == 1053.50
    wrong_value = copy.deepcopy(snapshot)
    wrong_value["holdings"][0]["market_value"] += 100
    with pytest.raises(ValueError):
        study.closing([wrong_value], wrong_value["date"])


def test_repeated_input_is_idempotent_and_changed_input_is_rejected(tmp_path):
    path = tmp_path / "session.json"
    witnessed = {"original_trade_sha256": "a" * 64}
    study.freeze(path, witnessed)
    study.freeze(path, witnessed)
    before = path.read_bytes()
    with pytest.raises(ValueError):
        study.freeze(path, {"original_trade_sha256": "b" * 64})
    assert path.read_bytes() == before


def test_open_risk_cannot_supply_apparent_second_phase_profit():
    # A late gain in the first group's outstanding shares is still first-phase risk.
    dates = [f"2027-01-{i:02d}" for i in range(1, 23)]
    episodes = [
        {"stop_day": day, "date": day, "code": f"example-{i % 3}"}
        for i, day in enumerate(dates, start=1)
    ]
    daily = [
        {"day": day, "stress_control": 1000, "stress_challenger": 1001 + i,
         "paired_episode_closed": i >= 12}
        for i, day in enumerate(dates, start=1)
    ]
    evidence = {
        "daily": daily, "initial": {"stress_equity": 1000},
        "gaps": [], "stress_delta_yuan": 23, "suppressed_tickets": episodes,
    }
    review = study.phase_evidence(evidence)
    assert review["phase_cut"] == dates[11]
    assert review["phase_episode_counts"] == [12, 10]
    assert review["eligible_for_human_review"]
    daily[-1]["paired_episode_closed"] = False
    assert not study.phase_evidence(evidence)["eligible_for_human_review"]
