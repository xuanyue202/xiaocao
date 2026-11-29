"""History carries settle independently at the same bounded, observed close."""

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_pause_carry as carry
import research_pause_opportunities as pause


def stamp(d):
    return datetime.fromisoformat(d + "T15:17:00+08:00")


@pytest.fixture
def registered(tmp_path, monkeypatch):
    row = {
        "asof": carry.ANCHOR, "unsold": 300, "buy_quantity": 300, "final_cash": 3994,
        "realized_increment_vs_cash": 0, "cash_out": 6006, "sales": [], "buy_fee": 6,
        "sell_fees_paid": 0,
    }
    rows = {"normal": row, "stress": row}
    dates = {"2026-11-20": ["A"], "2026-11-26": ["B"]}
    data = {
        "cash_control": {"capital": 10000},
        "originals": {d: {"selected_before_fill": v} for d, v in dates.items()},
        "remove_performance_gate_only": {"2026-11-26_with_participation_and_rollover": rows},
        "distinct_research_case_allow_fresh_recheck_and_marketable_retry": {
            "ask": {"participation_limited_until_exit": rows},
        },
    }
    source = tmp_path / carry.SOURCE
    source.parent.mkdir(parents=True)
    raw = json.dumps(data).encode()
    source.write_bytes(raw)
    monkeypatch.setattr(carry, "SOURCE_SHA256", hashlib.sha256(raw).hexdigest())
    carry.register(tmp_path, stamp("2026-11-29"))
    return tmp_path


def test_partial_carry_uses_shared_quotes_rolls_and_reconciles(registered, monkeypatch):
    day = "2026-11-30"
    sessions = [carry.ANCHOR, day]
    calls = []
    first = {"trade": 21, "vol": 10_000, "down": 19, "bid_shares": None, "sellable": True}
    pause.freeze(pause.folder(registered) / "days" / (day + ".json"), {
        "day": day, "quotes": {"B": first}, "gaps": ["A: opening proof unavailable"],
        "quote_errors": {},
    })

    def fetch(client, code, d):
        calls.append((d, code))
        if d == day:
            return {**first, "trade": 19, "bid_shares": 0}
        return {**first, "vol": 1_000_000}

    monkeypatch.setattr(pause, "closing_quote", fetch)
    receipt = carry.observe(registered, day, sessions, None, clock=lambda: stamp(day))
    assert calls == [(day, "A")]
    assert receipt["accounts"]["ask/normal"]["lots"][0]["shares"] == 300
    assert receipt["accounts"]["remove_pause_only/normal"]["lots"][0]["shares"] == 200
    assert receipt["accounts"]["remove_pause_only/stress"]["lots"][0]["shares"] == 300
    assert receipt["gaps"] == []
    assert carry.observe(registered, day, sessions, None, clock=lambda: stamp(day)) == receipt
    assert calls == [(day, "A")]
    next_day = "2026-12-01"
    last = carry.observe(registered, next_day, sessions + [next_day], None, clock=lambda: stamp(next_day))
    assert calls == [(day, "A"), (next_day, "A"), (next_day, "B")]
    assert last["previous"] == receipt["sha256"]
    for arm in carry.status(registered)["arms"].values():
        assert arm["state"] == "closed" and arm["net_vs_cash_cents"] == arm["realized_cents"]


def test_missing_quote_or_session_sticks_but_volume_block_is_observed(registered, monkeypatch):
    day = "2026-11-30"
    sessions = [carry.ANCHOR, day]
    pause.register(registered, stamp("2026-11-29"))
    monkeypatch.setattr(pause, "opening", lambda root, day: {
        "status": "paused", "gaps": [], "original_cash_cents": 1000000,
        "orders": [{"code": "B", "shares": 200, "minute_shares": 100000, "price": 10}]})
    calls = []

    def fetch(client, code, d):
        calls.append(code)
        if d == day and code == "B":
            raise ValueError("no 15:00 bid")
        return {"trade": 21, "vol": 900_000, "down": 19, "bid_shares": None, "sellable": True}

    monkeypatch.setattr(pause, "closing_quote", fetch)
    original = pause.observe(registered, day, sessions, None, clock=lambda: stamp(day))
    assert original["quote_errors"] == {"B": "no 15:00 bid"}
    first = carry.observe(registered, day, sessions, None, clock=lambda: stamp(day))
    assert calls == ["B", "A"]
    assert first["gaps"] == ["B: no 15:00 bid"]
    late = "2026-12-02"
    carry.observe(registered, late, [*sessions, "2026-12-01", late], None, clock=lambda: stamp(late))
    status = carry.status(registered)
    assert status["coverage_gaps"][late] == ["missed_session:2026-12-01"]
    assert status["arms"]["ask/normal"]["state"] == "closed"
    assert status["arms"]["remove_pause_only/stress"]["state"] == "conditional_closed"
    incomplete = status["arms"]["remove_pause_only/stress"]
    assert incomplete["uncertain_since"] == day
    assert incomplete["net_vs_cash_cents"] is None
    assert incomplete["conditional_net_vs_cash_cents"] == incomplete["realized_cents"]
    assert status["arms"]["ask/normal"]["conditional_net_vs_cash_cents"] is None


def test_anchor_tampering_and_backfill_rejected(registered):
    day = "2026-11-30"
    with pytest.raises(ValueError, match="current certified"):
        carry.observe(registered, day, [carry.ANCHOR, day], None, clock=lambda: stamp("2026-12-01"))
    day_path = carry.folder(registered) / "anchors" / (carry.SOURCE_SHA256 + ".json")
    day_path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="anchor changed"):
        carry.status(registered)
