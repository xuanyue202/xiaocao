"""Independent, funded observation of pauses with source and maturity boundaries."""

import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_pause_opportunities as pause

from tests.test_paper_opening_high import CODE, DATE, validate, window
from xiaocao.live import paper_decision_support as support


def test_slot_freezes_the_benchmark_even_when_actual_paper_b_remains_flat(monkeypatch):
    px, proof = validate(window())
    monkeypatch.setattr(
        support.kol_policy,
        "buy_adjustment",
        lambda decision, code: {
            "scale": 1.0,
            "skip": False,
            "reason": "ok",
            "decision_id": None,
        },
    )
    record = {
        "code": CODE,
        "execution_price": px,
        "mode_exec_planned_shares": 200,
        "_paper_fill": {
            "basis": pause.CONSERVATIVE_COST_BASIS,
            "fill_eligibility_basis": "limit_vwap",
            "fill_cost_evidence": proof,
        },
    }
    risk = {"deploy_factor": 0.5, "status": "REDUCED", "receipt_sha256": "r"}
    funded, slots = support.apply_buy_policy(
        [record], {"status": "expired"}, risk, kill_factor=0, fee_rate=0.0001
    )
    assert not funded and slots[0]["final_shares"] == 0
    verified = pause.verify_entry(slots[0], DATE)
    assert (
        verified["price"] == px and verified["minute_shares"] == proof["raw_bar"]["vol"]
    )
    slots[0]["paused_entry"]["price"] = px - 0.01
    with pytest.raises(ValueError, match="proof mismatch"):
        pause.verify_entry(slots[0], DATE)


def test_closed_minute_depth_and_original_cash_limit():
    account = pause.new_account()
    account.update(initial=1000000, cash=1000000)
    source = {
        "original_cash_cents": 300000,
        "orders": [{"code": "X", "shares": 1700, "price": 10, "minute_shares": 600000}],
    }
    trades, _ = pause.transact(account, source, "2026-11-30", {}, pause.COSTS["normal"])
    assert trades[0]["shares"] == 200 and account["cash"] == 1000000 - trades[0]["cost"]
    due = {"trade": 9.5, "down": 9.5, "vol": 80000, "bid_shares": 150, "sellable": True}
    cash_only = {"orders": []}
    trades, _ = pause.transact(
        account, cash_only, "2026-12-01", {"X": due}, pause.COSTS["normal"]
    )
    assert trades[0]["shares"] == 100 and account["lots"][0]["shares"] == 100
    trades, _ = pause.transact(
        account, cash_only, "2026-12-02", {"X": due}, pause.COSTS["normal"]
    )
    assert (
        not account["lots"]
        and account["realized"] == account["cash"] - account["initial"]
    )


def test_pause_journal_observes_no_action_gaps_and_next_supported_close_once(
    tmp_path, monkeypatch
):
    names = ["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"]

    def ts(day):
        return datetime.fromisoformat(day + "T15:17+08:00")

    pause.register(tmp_path, ts("2026-11-29"))
    assert pause.status(tmp_path)["sessions"] == 0
    open_source = {
        "status": "paused",
        "orders": [{"code": "X", "shares": 1700, "price": 10, "minute_shares": 600000}],
        "gaps": [],
        "original_cash_cents": 5000000,
    }
    empty = {"status": "no_baseline", "orders": [], "gaps": []}
    monkeypatch.setattr(
        pause, "opening", lambda root, day: open_source if day == names[1] else empty
    )
    monkeypatch.setattr(
        pause,
        "closing_quote",
        lambda client, code, day: {
            "trade": 12,
            "down": 9,
            "vol": 1000000,
            "sellable": True,
            "bid_shares": None,
        },
    )
    first = pause.observe(
        tmp_path, names[1], names[:2], None, clock=lambda: ts(names[1])
    )
    assert (
        first["trades"]["normal"][0]["shares"] == 1700
        and first["trades"]["stress"][0]["shares"] == 1500
    )
    assert (
        pause.observe(tmp_path, names[1], names[:2], None, clock=lambda: ts(names[1]))
        == first
    )
    last = pause.observe(tmp_path, names[3], names, None, clock=lambda: ts(names[3]))
    assert last["gaps"] == ["missed_session:" + names[2]]
    out = pause.status(tmp_path)
    assert out["arms"]["stress"]["modeled_realized_cents"] > 0
    assert out["arms"]["stress"]["closed_cohort_days"] == 0
    assert out["arms"]["stress"]["complete_path_mark_minus_cash_cents"] is None
    assert out["next_review"] == "reconcile_evidence"
    with pytest.raises(ValueError, match="natural"):
        pause.observe(tmp_path, names[2], names, None, clock=lambda: ts(names[3]))


def test_missing_bid_at_down_limit_does_not_prove_sale(monkeypatch):
    monkeypatch.setattr(pause, "bar", lambda *args: {"trade": 9, "vol": 130000})
    monkeypatch.setattr(
        pause,
        "close_guard",
        lambda *args, **kwargs: {"down": 9, "upper": 11, "bid_shares": None, "quote_at": "15:03"},
    )
    with pytest.raises(ValueError, match="depth missing"):
        pause.closing_quote(None, "X", "2026-11-30")


@pytest.mark.parametrize("bid", [None, 0, 8.99, 11.01])
def test_down_limit_sale_needs_valid_bid_on_same_quote(monkeypatch, bid):
    monkeypatch.setattr(pause, "bar", lambda *args: {"trade": 9, "vol": 130000})
    monkeypatch.setattr(pause, "close_guard", lambda *args, **kw: {
        "down": 9, "upper": 11, "bid_price": bid, "bid_shares": 1000})
    with pytest.raises(ValueError, match="bid price"):
        pause.closing_quote(None, "X", "2026-11-30")


def test_opening_impact_keeps_exchange_price_fees_and_total_cash_consistent():
    high = 100.0
    source = {
        "original_cash_cents": 100_000_000,
        "orders": [{"code": "X", "price": high, "upper": 100.01, "shares": 5000, "minute_shares": 10_000_000}],
    }
    account = pause.new_account()
    account["cash"] = account["initial"] = source["original_cash_cents"]
    trades, _ = pause.transact(account, source, DATE, {}, pause.COSTS["stress"])
    buy = trades[0]
    # The 15 bp price would be 100.15. The fee base is the permitted 100.01.
    actual, fees = pause.cash_amount(5000, 100.01, True)
    assert buy["px"] == "100.01" and buy["fee"] == fees
    assert buy["impact_cents"] == 14 * 5000
    assert buy["cost"] == actual + buy["impact_cents"]
    assert account["cash"] + account["lots"][0]["basis"] == account["initial"]
    # An allowance covering only the fill and fees cannot fund the impact.
    source["original_cash_cents"] = actual
    account = pause.new_account()
    account["cash"] = account["initial"] = actual
    trades, _ = pause.transact(account, source, DATE, {}, pause.COSTS["stress"])
    assert trades[0]["shares"] == 4900


@pytest.mark.parametrize("offers,expected", [(0, 0), (190, 100)])
def test_one_price_upper_limit_uses_only_visible_in_minute_offers(offers, expected):
    raw = {"upPrice": "10", "sellVol1": str(offers), "sellPrice1": 10 if offers else 0}
    later = {**raw, "sellVol1": 100_000, "sellPrice1": 10}
    evidence = {"raw_bar": {"low": 10}, "opening_high_proof": {
        "observations": [{"raw_quote": raw}, {"raw_quote": later}]}}
    liquidity = pause.entry_liquidity(evidence, 10)
    account = pause.new_account()
    account["initial"] = account["cash"] = 1_000_000
    slot = {"code": "X", "shares": 500, "price": 10, "minute_shares": 10_000_000, **liquidity}
    trades, _ = pause.transact(account, {"orders": [slot], "original_cash_cents": account["cash"]},
                               DATE, {}, pause.COSTS["normal"])
    assert sum(lot["shares"] for lot in account["lots"]) == expected
    if not expected:
        assert trades[0]["status"] == "upper_limit_no_executable_offer_lot"
    else:
        assert trades[0]["impact_cents"] > 0 and float(trades[0]["px"]) == 10


@pytest.mark.parametrize("upper,trade", [("nan", 9.5), ("Infinity", 11), (9, 9), (8, 9), (11, "11.01")])
def test_closing_trade_needs_both_valid_band_ends(monkeypatch, upper, trade):
    monkeypatch.setattr(pause, "bar", lambda *args: {"trade": trade, "vol": "80000"})
    monkeypatch.setattr(pause, "close_guard", lambda *args, **kw: {"down": "9", "upper": upper})
    with pytest.raises(ValueError):
        pause.closing_quote(None, "X", DATE)


def test_numeric_quote_strings_are_accepted_at_down_limit(monkeypatch):
    monkeypatch.setattr(pause, "bar", lambda *args: {"trade": "9", "vol": "80000"})
    monkeypatch.setattr(pause, "close_guard", lambda *args, **kw: {
        "down": "9", "upper": "11", "bid_price": "9.00", "bid_shares": "200"})
    quote = pause.closing_quote(None, "X", DATE)
    assert quote["trade"] == quote["down"] == quote["bid_price"] == 9
    assert quote["upper"] == 11 and quote["bid_shares"] == 200
