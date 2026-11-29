from datetime import timedelta
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_entry_clock as runner
from xiaocao.research.entry_clock import COSTS, cash_effect, new_accounts, settle


DAY = "2026-11-30"
NEXT = "2026-12-01"
CODE = "600519.XSHG"


class Clock:
    def __init__(self, day, minute):
        self.value = runner.at(day, minute)

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += timedelta(seconds=seconds)


class Quotes:
    def __init__(self, missing=()):
        self.missing = missing

    def minute_line(self, code, trade_date, count):
        self.day = trade_date
        return [
            dict(
                code=code, tradeDate=trade_date, tradeTime=t, trade=price, vol=1_000_000
            )
            for t, price in (
                ("0931", 10.15),
                ("0945", 10.05),
                ("0946", 10.00),
                ("1500", 10.50),
            )
            if t not in self.missing
        ]

    def second_line_detail_info(self, code):
        return {
            code: dict(
                code=code,
                tradeStatus="T",
                tradeDate=self.day,
                tradeTimestamp="15:01:57:000",
                downPrice=9, upPrice=12, buyPrice1=10.50,
                buyVol1=10000,
            )
        }


def exercise(family, missing=(), start="0929"):
    state = dict(activated_at=DAY + "T09:17:00+08:00", accounts=new_accounts(), days={})
    quote = Quotes(missing)
    clock = Clock(DAY, start)
    row = dict(
        code=CODE,
        mode="test",
        mode_state="ACTIVE",
        open=10,
        up_price=11,
        down_price=9,
        basket_price=10.4,
        mode_exec_rank=1,
    )
    universe = {"selected": [], "cold": [], "frozen_count": 1}
    universe[family] = [row]
    runner.morning(
        state,
        DAY,
        "2026-11-27",
        quote,
        lambda: None,
        clock.now,
        clock.sleep,
        lambda *_: {"universe": universe},
    )
    return state, quote, clock


def test_original_pair_two_independent_accounts_and_t1():
    state, q, clock = exercise("selected")
    a = state["accounts"]
    early = a["selected_0931/normal"]
    late = a["selected_0946/normal"]
    assert early["lots"][0]["shares"] == late["lots"][0]["shares"]
    assert early["cash"] < late["cash"] and a["cash/normal"]["cash"] == 10_000_000
    runner.morning(state, DAY, "2026-11-27", q, lambda: None, clock.now, clock.sleep)
    assert early["buys"] == 1
    for day in (DAY, NEXT, NEXT):
        clock = Clock(day, "1517")
        runner.eod(state, day, q, lambda: None, clock.now, clock.sleep)
        if day == DAY:
            assert early["lots"] and early["realized"] == 0
    assert not early["lots"] and 0 < early["realized"] < late["realized"]
    assert early["cash"] == 10_000_000 + early["realized"]
    assert runner.report(state)["mature_opportunity_days"]["selected"]["dates"] == [DAY]


def test_cold_breadth_uses_separate_minute_and_complete_universe():
    good, _, _ = exercise("cold")
    p = good["days"][DAY]["phases"]
    assert (
        p["0945"]["decision"]["qualifies"]
        and not p["0931"]["effects"]["selected_0931/normal"]
    )
    assert p["0946"]["effects"]["cold_0946/normal"][0]["price"] == 10.01
    gap, _, _ = exercise("cold", ("0945",))
    assert gap["days"][DAY]["phases"]["0945"]["status"] == "gap"
    assert gap["accounts"]["cold_0946/normal"]["buys"] == 0


def test_late_original_cannot_admit_single_side_of_pair():
    state, _, _ = exercise("selected", start="0932")
    assert state["days"][DAY]["phases"]["0931"]["status"] == "gap"
    assert state["accounts"]["selected_0946/normal"]["buys"] == 0
    cold, _, _ = exercise("cold", start="0932")
    assert cold["accounts"]["cold_0946/normal"]["buys"] == 1


def test_partial_exit_and_missing_price_keep_cost_basis():
    state, _, _ = exercise("cold")
    a = state["accounts"]["cold_0946/normal"]
    lot = a["lots"][0].copy()
    guard = {CODE: {"code": CODE, "down": 9, "upper": 12, "bid_shares": 0, "bid_price": 0,
                    "quote_at": NEXT + "T15:00:00+08:00"}}
    settle(a, NEXT, {CODE: {"trade": 9, "vol": 90000}}, guard, COSTS["normal"])
    assert a["lots"] == [lot]
    settle(a, NEXT, {}, guard, COSTS["normal"])
    assert a["nav"] is None and a["lots"] == [lot]
    day = "2026-12-02"
    guard[CODE]["quote_at"] = day + "T15:00:00+08:00"
    effect = settle(
        a, day, {CODE: {"trade": 10.52, "vol": 15000}}, guard, COSTS["normal"]
    )[0]
    assert (
        effect["shares"] == 100
        and a["lots"][0]["basis"] + effect["basis"] == lot["basis"]
    )
    assert a["realized"] == cash_effect(100, 10.52, False)[0] - effect["basis"]


def test_unknown_price_invalidates_only_the_affected_comparison():
    state, q, clock = exercise("selected", ("0931",))
    for day in (DAY, NEXT):
        clock = Clock(day, "1517")
        runner.eod(state, day, q, lambda: None, clock.now, clock.sleep)
    result = runner.report(state)
    assert result["returns_at_last_mark"]["normal"]["0946_less_0931_yuan"] is None
    assert result["mature_opportunity_days"]["selected"]["days"] == 0
    assert result["first_unpriced_path_event"]["selected_0931/normal"] == [DAY, "0931"]


def test_missing_0945_does_not_measure_cold_cash_as_a_tie():
    state, _, _ = exercise("cold", ("0945",))
    r = runner.report(state)
    assert r["returns_at_last_mark"]["normal"]["cold_less_cash_yuan"] is None
    assert r["returns_at_last_mark"]["normal"]["0946_less_0931_yuan"] == 0


def test_late_batch_cannot_apply_timely_partial_point():
    state = dict(activated_at=DAY, accounts=new_accounts(), days={})
    clock = Clock(DAY, "0929")
    rows = [
        dict(
            code=c,
            mode=m,
            mode_state="ACTIVE",
            open=10,
            up_price=11,
            down_price=9,
            basket_price=10.4,
            mode_exec_rank=i,
        )
        for i, (c, m) in enumerate(((CODE, "a"), ("000001.XSHE", "b")), 1)
    ]

    class Partial(Quotes):
        def minute_line(self, code, trade_date, count):
            return (
                []
                if code == "000001.XSHE"
                else super().minute_line(code, trade_date, count)
            )

    runner.morning(
        state,
        DAY,
        "2026-11-27",
        Partial(),
        lambda: None,
        clock.now,
        clock.sleep,
        lambda *_: {"universe": {"selected": rows, "cold": [], "frozen_count": 2}},
    )
    event = state["days"][DAY]["phases"]["0931"]
    assert (
        CODE in event["points"] and event["gaps"][CODE] == "batch_closed_after_deadline"
    )
    assert state["accounts"]["selected_0931/normal"]["buys"] == 0


def test_missing_whole_session_does_not_advance_mark():
    state, q, _ = exercise("cold")
    clock = Clock(DAY, "1517")
    runner.eod(state, DAY, q, lambda: None, clock.now, clock.sleep)
    state["days"][NEXT] = {
        "phases": {
            x: {"status": "gap", "reason": "missed"} for x in (*runner.PHASES, "1500")
        }
    }
    report = runner.report(state)
    assert report["last_marked_date"] == DAY
    assert report["returns_at_last_mark"]["normal"]["cold_less_cash_yuan"] is None

@pytest.mark.parametrize("quote_change,point,expected", [
    ({"bid_price": 0}, 9, "sell_guard_missing"),
    ({"bid_price": 8.99}, 9, "sell_guard_missing"),
    ({"bid_price": 12.01}, 9, "sell_guard_missing"),
    ({"bid_shares": 0}, 9, "sell_guard_missing"),
    ({"bid_shares": 99.5}, 9, "sell_guard_missing"),
    ({"quote_at": NEXT+"T15:01:00+08:00"}, 9, "sell_guard_missing"),
    ({"bid_price": 0, "bid_shares": 0}, 9, "liquidity_deferred"),
    ({"upper": None}, 10, "close_missing"),
    ({"code": "wrong"}, 10, "close_missing"),
    ({}, 12.01, "close_missing"),
])
def test_exit_evidence_distinguishes_bad_marks_from_unproved_depth(quote_change, point, expected):
    state, _, _ = exercise("cold")
    guard = {"code": CODE, "quote_at": NEXT+"T15:00:05+08:00", "down": 9, "upper": 12,
             "bid_price": 9, "bid_shares": 300, **quote_change}
    account = state["accounts"]["cold_0946/normal"]
    original = account["lots"][0].copy()
    effects = settle(account, NEXT, {CODE: {"trade": point, "vol": 100_000}}, {CODE: guard}, COSTS["normal"])
    assert effects[0]["status"] == expected and account["realized"] == 0
    assert (account["nav"] is None) == (expected == "close_missing")
    assert account["lots"] == [original]
    next_day = "2026-12-02"
    valid = {**guard, "code": CODE, "quote_at": next_day+"T15:00:00+08:00", "upper": 12,
             "bid_price": "9.00", "bid_shares": "300"}
    effects = settle(account, next_day, {CODE: {"trade": 9, "vol": 100000}}, {CODE: valid}, COSTS["normal"])
    assert effects[0]["status"] == "model_sell" and effects[0]["shares"] == 300


def test_two_lots_in_an_arm_share_one_closing_depth():
    guard = {CODE: {"code": CODE, "quote_at": NEXT+"T15:00:15+08:00", "down": 9, "upper": 12,
                    "bid_price": 9, "bid_shares": 100}}
    a = new_accounts()["cash/normal"]
    a["lots"] = [{"code": CODE, "entry": DAY, "shares": 100, "basis": 90000} for _ in range(2)]
    effects = settle(a, NEXT, {CODE: {"trade": 9, "vol": 999999}}, guard, COSTS["normal"])
    assert [v["status"] for v in effects] == ["model_sell", "liquidity_deferred"]
    assert len(a["lots"]) == 1 and a["lots"][0]["shares"] == 100

def test_provider_close_rejects_ambiguous_rows_and_preserves_print_when_depth_missing():
    from research_forward_quotes import close_guard
    from xiaocao.research.entry_clock import ClosingMarket
    row = dict(code=CODE, tradeStatus="T", tradeDate=NEXT.replace("-", ""), tradeTimestamp="15:00:00",
               downPrice="9", upPrice="12", buyVol1="500", buyPrice1=float("nan"))

    class Provider:
        def __init__(self, rows):
            self.rows = rows

        def second_line_detail_info(self, code):
            return self.rows

    assert close_guard(Provider([row, row]), CODE, NEXT) is None
    guarded = close_guard(Provider([row]), CODE, NEXT)
    assert guarded["bid_price"] is None and guarded["upper"] == 12
    market = ClosingMarket.from_evidence(CODE, NEXT, {"trade": 9, "vol": 1e5}, guarded)
    assert market.price == 9
    with pytest.raises(ValueError):
        market.capacity(guarded, COSTS["normal"])
