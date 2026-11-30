from __future__ import annotations

import datetime as dt
import json

from xiaocao.research import weekly_mode_cash as study


def rows(items):
    return b"".join(json.dumps(x).encode() + b"\n" for x in items)


def fixture():
    start = study.START
    prior = sorted((start - dt.timedelta(days=i)).isoformat() for i in range(1, 36)
                   if (start - dt.timedelta(days=i)).weekday() < 5)
    d, e = "2026-11-30", "2026-12-01"
    dates = prior + [d, e]
    bars = [dict(code=c, date=date.replace("-", ""), bars=241, source="minute_reconstructed",
                 close=110 if date in prior[-21:-19] else 80 if date <= study.ANCHOR else 150)
            for c in study.MARKET_INDEX_CODES for date in dates]
    codes = ["000001.XSHE", "000002.XSHE"]
    lots = [{"entry_date": d, "code": c, "mode": "A", "decision": decision,
             "mode_state_window": 20, "mode_evidence_latest_date": prior[-1],
             "paper_bought_shares": 200}
            for c, decision in zip(codes, ["cash", "keep"])]
    positions = [dict(book="B", entry_date=d, exit_date=e, shares=200, gross_notional=2000,
                      entry_fee=2, entry_cash_out=2002, entry_price=10, source="original", code=c)
                 for c in codes]
    anchor = 123393.87
    cash = anchor
    events = []
    for date, side, code, price, qty in [(d, "BUY", codes[0], 10, 200), (d, "BUY", codes[1], 10, 200),
                                          (e, "SELL", codes[0], 5, 100), (e, "SELL", codes[1], 20, 200),
                                          (e, "SELL", codes[0], 4, 100)]:
        cash = round(cash + (-qty * price - 2 if side == "BUY" else qty * price - 2), 2)
        events.append(dict(book="B", date=date, ts=date + "T09:32:00", side=side, code=code, price=price,
                           shares=qty, gross_notional=qty * price, fee=2, cash_after=cash, source="original"))
    marks = [dict(book="B", date=date, ts=date + "T15:10:00", cash=amount, total_equity_after_exit_fee=amount,
                  holdings=held, open_positions=len(held))
             for date, amount, held in [(study.ANCHOR, anchor, []), (d, events[1]["cash_after"],
                                         [dict(code=c, entry_date=d, shares=200, latest_time=d + " 15:00:00:000",
                                               latest_price=10) for c in codes]), (e, cash, [])]]
    raw = {study.DAILY: rows(bars), study.POSITIONS: rows(positions), study.TRADES: rows(events),
           study.CALENDAR: json.dumps(dict(open_dates=dates, as_of=e, source="p-xcapi")).encode(),
           study.HOLDINGS: rows(marks)}
    return raw, {"sessions": [], "mode_return_screen_gaps": [], "mode_return_lots": lots}


def test_same_capital_costs_conflicting_signals_and_original_partial_exits():
    raw, reserve = fixture()
    r = study.weekly(raw, dt.date(2026, 12, 1), reserve, registered_day="2026-11-30")
    assert r["status"] == "observed", r
    assert r["coverage"]["mode_windows"] == 1
    assert r["coverage"]["market_by_mode"] == {"weak/keep": 1, "weak/cash": 1}
    assert r["markets"]["2026-11-30"]["through"] == "2026-11-27"
    normal, stress = r["costs"]["normal"], r["costs"]["stress"]
    # Two debits of 2,006.02, then three separate sell commissions.
    assert normal["original"]["cash_cents"] == 12339387 - 2 * 200602 + 49449 + 399096 + 39460
    assert normal["mode_cash"]["delta_pp"] > 0
    assert r["post_registration"]["costs"]["normal"]["mode_cash"]["delta_pp"] == 0
    assert all(lot["original_ticket_cost_cents"]["normal"] == 200602 and lot["exit_date"] == "2026-12-01"
               for lot in r["lots"].values())
    assert stress["mode_cash"]["delta_ex_best_pp"] == 0
    assert normal["weak_cash"]["cash_cents"] == r["initial_cash_cents"]
    assert normal["weak_half"]["bought_shares"] == {k: 100 for k in r["lots"]}
    assert normal["mode_cash"]["avoided_losses"] == normal["weak_cash"]["forgone_winners"] == 1
    assert all(not arm["open_shares"] for arm in normal.values())
    assert normal["mode_cash"]["return_pct"] > stress["mode_cash"]["return_pct"]
    assert normal["mode_cash"]["avoided_loss_cents"] > 100000
    assert normal["weak_cash"]["forgone_gain_cents"] > 190000
    ex = normal["original"]["largest_weak_positive_winner"]
    assert ex["lot"] == "2026-11-30/000002.XSHE"
    assert ex["all_arms_without_lot_return_pct"]["mode_cash"] == 0
    assert normal["original"]["week_return_pct"] == normal["original"]["return_pct"]


def test_unknown_decision_and_missing_benchmark_retain_original():
    raw, reserve = fixture()
    del raw[study.DAILY]
    reserve["mode_return_lots"][0]["decision"] = "unknown"
    report = study.weekly(raw, dt.date(2026, 12, 1), reserve)
    assert report["status"] == "evidence_gap"
    for arms in report["costs"].values():
        assert arms["original"]["bought_shares"] == arms["mode_cash"]["bought_shares"] == arms["weak_cash"]["bought_shares"]


def test_anchor_cash_and_unsettled_marks_cannot_prove_funded_path():
    raw, reserve = fixture()
    snap = [json.loads(line) for line in raw[study.HOLDINGS].splitlines()]
    snap[1]["holdings"][0]["latest_time"] = "2026-11-27 15:00:00"
    raw[study.HOLDINGS] = rows(snap)
    report = study.weekly(raw, dt.date(2026, 12, 1), reserve)
    assert report["status"] == "evidence_gap"
    assert report["costs"]["normal"]["original"]["max_drawdown_pct"] is None
    assert report["costs"]["normal"]["original"]["return_pct"] is not None
    snap[0]["cash"] -= 1
    raw[study.HOLDINGS] = rows(snap)
    report = study.weekly(raw, dt.date(2026, 12, 1), reserve)
    assert report["status"] == "evidence_gap" and not report["costs"]


def test_prior_plan_and_empty_forward_sessions():
    raw, reserve = fixture()
    assert study.weekly({}, dt.date(2026, 11, 27), {})["status"] == "not_started"
    reserve["mode_return_lots"] = []
    raw[study.POSITIONS] = raw[study.TRADES] = b""
    snapshots = [json.loads(x) for x in raw[study.HOLDINGS].splitlines()]
    for s in snapshots:
        s.update(cash=123393.87, holdings=[], open_positions=0)
    raw[study.HOLDINGS] = rows(snapshots)
    empty = study.weekly(raw, dt.date(2026, 12, 1), reserve)
    assert empty["status"] == "zero_opportunity"
    reserve["mode_return_screen_gaps"] = [{"day": "2026-11-30"}]
    assert study.weekly(raw, dt.date(2026, 12, 1), reserve)["status"] == "evidence_gap"
