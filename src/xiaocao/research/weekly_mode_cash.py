"""Funded forward comparisons on frozen Paper B originals; a read-only weekly observer."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections import Counter, defaultdict
from decimal import Decimal
from zoneinfo import ZoneInfo

from xiaocao.live.data_health import MARKET_INDEX_CODES
from xiaocao.live.paper_research import day, money, number
from xiaocao.research.breakout_coverage import open_dates
from xiaocao.research.paper_reserve_coverage import COST_BP, START, _cash, _fen
from xiaocao.research.weekly_production_adapter import POSITIONS, TRADES, _entry, _trade_matches

DAILY = "output/live/daily_reconstructed.jsonl"
CALENDAR = "output/live/book_t_v2_trading_calendar.json"
HOLDINGS = "output/live/paper_holdings_snapshots.jsonl"
ANCHOR = "2026-11-27"
POLICIES = ("original", "mode_cash", "weak_cash", "weak_half")
CHINA = ZoneInfo("Asia/Shanghai")


def _check(condition, label):
    if not condition:
        raise ValueError(label)


def _rows(raw):
    return (json.loads(line) for line in raw.splitlines() if line.strip())


def _clock(value, date):
    stamp = dt.datetime.fromisoformat(value)
    # Original Paper runner stores Shanghai local time without an offset.
    local = stamp.astimezone(CHINA) if stamp.tzinfo else stamp.replace(tzinfo=CHINA)
    _check(local.date().isoformat() == date, "timestamp_date_mismatch")
    return local


def _market(contents, calendar, dates):
    closes = defaultdict(set)
    for row in _rows(contents.get(DAILY, b"")):
        if (row.get("code") in MARKET_INDEX_CODES and row.get("source") == "minute_reconstructed"
                and row.get("bars") == 241):
            date = dt.date.fromisoformat(row["date"]).isoformat()
            price = number(row["close"], "index_close")
            if price > 0:
                closes[date, row["code"]].add(price)
    states = {}
    for date in dates:
        i = calendar.index(date)
        _check(i >= 21, "market_calendar_lookback_missing")
        first, last = calendar[i - 21], calendar[i - 1]
        returns = []
        for code in sorted(MARKET_INDEX_CODES):
            a, b = closes[first, code], closes[last, code]
            if len(a) == len(b) == 1:
                returns.append(next(iter(b)) / next(iter(a)) - 1)
        mean = sum(returns) / 4 if len(returns) == 4 else None
        states[date] = {"start": first, "through": last, "prior_return_pct": float(mean * 100) if mean is not None else None,
                        "state": "unknown" if mean is None else "weak" if mean < 0 else "nonweak"}
    return states


def _snapshots(contents, dates):
    snapshots = {}
    want = {ANCHOR, *dates}
    for row in _rows(contents[HOLDINGS]):
        date = row.get("date")
        if row.get("book") != "B" or date not in want:
            continue
        stamp = _clock(row["ts"], date)
        if stamp.time() < dt.time(15):
            continue
        prev = snapshots.get(date)
        if prev and stamp == prev[0]:
            _check(row == prev[1], "conflicting_close_snapshots:" + date)
        if not prev or stamp > prev[0]:
            snapshots[date] = (stamp, row)
    return {d: row for d, (_, row) in snapshots.items()}


def _inputs(contents, dates, snapshots, reserve, markets):
    start, end = START.isoformat(), dates[-1]
    positions = {}
    for row in _rows(contents[POSITIONS]):
        if row.get("book") == "B" and start <= day(row["entry_date"]) <= end:
            key = row["entry_date"] + "/" + row["code"]
            _check(key not in positions, "ambiguous_position:" + key)
            positions[key] = row
    decisions = {}
    for row in reserve["mode_return_lots"]:
        key = row["entry_date"] + "/" + row["code"]
        _check(key not in decisions, "ambiguous_signal:" + key)
        decisions[key] = row

    events = defaultdict(list)
    dates_set = set(dates)
    for line, row in enumerate(_rows(contents[TRADES]), 1):
        if row.get("book") == "B" and start <= day(row["date"]) <= end:
            date = row["date"]
            _check(date in dates_set, "trade_outside_session_calendar:" + date)
            events[date].append((_clock(row["ts"], date), line, row))

    anchor = snapshots[ANCHOR]
    _check(anchor["holdings"] == [] and anchor["open_positions"] == 0
           and anchor["cash"] == anchor["total_equity_after_exit_fee"], "anchor_must_be_flat")
    initial = _fen(money(anchor["cash"], "anchor"))
    _check(initial == 12339387, "registered_anchor_changed")
    cash = initial
    live, lots, moves, marks, gaps = {}, {}, defaultdict(list), {}, []
    seen = set()
    for date in dates:
        for stamp, line, row in sorted(events[date], key=lambda item: item[:2]):
            code, side, qty = row["code"], row["side"], row["shares"]
            _check(type(qty) is int and qty > 0 and side in {"BUY", "SELL"}, "invalid_trade_shape")
            gross = money(row["gross_notional"], "gross", nonnegative=True)
            fee = money(row["fee"], "fee", nonnegative=True)
            _check(gross > 0, "invalid_gross")
            if side == "BUY":
                key = date + "/" + code
                _check(key not in seen and code not in live and qty % 100 == 0, "overlapping_or_odd_buy:" + key)
                pos = positions[key]
                _trade_matches(row, _entry(pos))
                _check(pos["source"] == row["source"], "buy_source_mismatch:" + key)
                signal = decisions.get(key)
                if signal:
                    _check(signal["paper_bought_shares"] == qty, "terminal_quantity_mismatch:" + key)
                else:
                    gaps.append("missing_buy_terminal:" + key)
                decision = signal["decision"] if signal else "unknown"
                _check(decision in {"keep", "cash", "unknown"}, "invalid_mode_decision")
                lots[key] = {"code": code, "date": date, "mode": signal.get("mode") if signal else None,
                             "decision": decision, "market": markets[date]["state"], "original_shares": qty,
                             "buy_line": line, "sell_lines": [],
                             "original_ticket_cost_cents": {label: _cash(gross, True, bp) for label, bp in COST_BP.items()}}
                if signal:
                    for field in ("mode_return_raw", "mode_evidence_latest_date", "mode_state_window",
                                  "terminal_receipt_sha256", "snapshot_raw_sha256"):
                        lots[key][field] = signal.get(field)
                live[code] = [key, qty]
                seen.add(key)
                cash -= _fen(gross + fee)
                remaining = qty
            else:
                key, remaining = live[code]
                _check(key[:10] < date and qty <= remaining, "original_sell_quantity_or_T1:" + key)
                _check(qty == remaining or qty % 100 == 0, "illegal_partial_sale:" + key)
                _check(abs(gross / qty - number(row["price"], "sell_price")) <= Decimal(".00006"),
                       "sell_price_mismatch:" + key)
                lots[key]["sell_lines"].append(line)
                cash += _fen(gross - fee)
                if qty == remaining:
                    del live[code]
                else:
                    live[code][1] -= qty
            _check(cash == _fen(money(row["cash_after"], "cash_after")), "posted_cash_mismatch:" + key)
            moves[date].append((key, side, qty, gross / qty, remaining))
        snapshot = snapshots.get(date)
        marks[date] = {}
        if snapshot is None:
            gaps.append("missing_close_snapshot:" + date)
            continue
        if events[date]:
            _check(_clock(snapshot["ts"], date) >= max(e[0] for e in events[date]), "snapshot_before_trade:" + date)
        _check(cash == _fen(money(snapshot["cash"], "close_cash")), "closing_cash_mismatch:" + date)
        held = snapshot["holdings"]
        _check(len(held) == len(live) == snapshot["open_positions"]
               and len({h["code"] for h in held}) == len(held), "closing_lot_count_mismatch:" + date)
        for h in held:
            key, remaining = live[h["code"]]
            _check(h["entry_date"] == key[:10] and h["shares"] == remaining, "closing_lot_identity_mismatch:" + key)
            try:
                # Some snapshots carry the last known quote from an earlier day.
                quote_day = str(h["latest_time"]).split()[0].split("T")[0]
                price = number(h["latest_price"], "mark_price")
                quote_time = str(h["latest_time"])[11:19]
                _check(day(quote_day) == date and dt.time(15) <= dt.time.fromisoformat(quote_time) <= _clock(snapshot["ts"], date).time()
                       and price > 0,
                       "missing_settled_mark")
                marks[date][key] = price
            except (KeyError, ValueError, TypeError):
                gaps.append("unproved_closing_mark:" + date + "/" + key)
    _check(seen == set(positions) and decisions.keys() <= seen, "original_lot_population_mismatch")
    for key, pos in positions.items():
        still_open = pos["code"] in live and live[pos["code"]][0] == key
        exit_day = pos.get("exit_date")
        _check(still_open == (not exit_day or day(exit_day) > end), "position_exit_mismatch:" + key)
        lots[key]["exit_date"] = None if still_open else exit_day
        if not still_open:
            _check(any(move[0] == key and move[1] == "SELL" and move[2] == move[4] for move in moves[exit_day]),
                   "position_final_exit_mismatch:" + key)
    return initial, lots, moves, marks, gaps


def _account(initial, lots, dates, moves, marks, bp, policy, restore=None, omit=None):
    cash = peak = initial
    drawdown = 0
    held, purchases, path, nav, missing = {}, {}, Counter(), {}, []
    for date in dates:
        for key, side, qty, price, remaining in moves[date]:
            lot = lots[key]
            if side == "BUY":
                if date != restore:
                    if (policy == "mode_cash" and lot["decision"] == "cash"
                            or policy == "weak_cash" and lot["market"] == "weak"):
                        qty = 0
                    elif policy == "weak_half" and lot["market"] == "weak":
                        qty = qty // 200 * 100
                if key == omit:
                    qty = 0
                while qty and _cash(price * qty, True, bp) > cash:
                    qty -= 100
                if lot["code"].startswith(("688", "689")) and qty < 200:
                    qty = 0
                held[key] = purchases[key] = qty
                flow = -_cash(price * qty, True, bp)
            else:
                # Match the fraction of the outstanding original; close the residual on the last ticket.
                qty = held[key] if qty == remaining else held[key] * qty // (remaining * 100) * 100
                held[key] -= qty
                flow = _cash(price * qty, False, bp)
            cash += flow
            path[key] += flow
        total = cash
        for key, qty in held.items():
            if not qty:
                continue
            mark = marks[date].get(key)
            if mark is None:
                total = None
                break
            total += _cash(mark * qty, False, bp)
        nav[date] = total
        if total is None:
            missing.append(date)
        else:
            peak = max(total, peak)
            drawdown = max(drawdown, 100 * (1 - total / peak))
    end = nav[dates[-1]]
    marked_contribution = dict(path)
    for key, qty in held.items():
        if qty:
            mark = marks[dates[-1]].get(key)
            marked_contribution[key] = (path[key] + _cash(mark * qty, False, bp)) if mark else None
    week_start = (dt.date.fromisoformat(dates[-1]) - dt.timedelta(days=dt.date.fromisoformat(dates[-1]).weekday())).isoformat()
    prior = [d for d in dates if d < week_start]
    week_anchor = nav[prior[-1]] if prior else initial
    return {"return_pct": None if end is None else (end / initial - 1) * 100,
            "week_return_pct": (end / week_anchor - 1) * 100 if week_anchor and end is not None else None,
            "week_opening_nav_cents": week_anchor,
            "max_drawdown_pct": None if missing else drawdown, "nav_cents": nav, "cash_cents": cash,
            "open_shares": {k: q for k, q in held.items() if q}, "missing_nav_dates": missing,
            "bought_shares": purchases, "lot_contribution_cents": marked_contribution}


def _economics(initial, lots, dates, moves, marks, bp, policies=POLICIES):
    arms = {p: _account(initial, lots, dates, moves, marks, bp, p) for p in policies}
    base = arms["original"]
    for policy in policies[1:]:
        result = arms[policy]
        if base["return_pct"] is None or result["return_pct"] is None:
            continue
        result["delta_pp"] = result["return_pct"] - base["return_pct"]
        targets = [k for k, lot in lots.items() if
                   (lot["decision"] == "cash" if policy == "mode_cash" else lot["market"] == "weak")]
        # The funded effect can also reach later orders through the cash constraint.
        # Restoring each trigger date separately measures that downstream effect as well.
        restored = {d: _account(initial, lots, dates, moves, marks, bp, policy, restore=d)["return_pct"]
                    for d in sorted({k[:10] for k in targets})}
        if restored and all(v is not None for v in restored.values()):
            best = min(restored, key=restored.get)
            result["best_affected_date"] = best
            result["delta_ex_best_pp"] = restored[best] - base["return_pct"]
        closed = [k for k in targets if k not in base["open_shares"] and k not in result["open_shares"]
                  and result["bought_shares"][k] < base["bought_shares"][k]]
        differences = [result["lot_contribution_cents"][k] - base["lot_contribution_cents"][k] for k in closed]
        result["avoided_losses"] = sum(v > 0 for v in differences)
        result["forgone_winners"] = sum(v < 0 for v in differences)
        result["avoided_loss_cents"] = sum(max(0, v) for v in differences)
        result["forgone_gain_cents"] = sum(max(0, -v) for v in differences)
        result["changed_other_lots"] = [k for k in lots if k not in targets
                                         and result["bought_shares"][k] != base["bought_shares"][k]]
    # Select the largest *realized* original winner among weak-market, positive-mode buys.
    # Remove that same lot in every path strictly as a concentration sensitivity.
    winners = [k for k, lot in lots.items() if lot["market"] == "weak" and lot["decision"] == "keep"
               and k not in base["open_shares"] and base["lot_contribution_cents"][k] > 0]
    if winners and policies == POLICIES:
        largest = max(sorted(winners), key=base["lot_contribution_cents"].get)
        base["largest_weak_positive_winner"] = {
            "lot": largest, "original_gain_cents": base["lot_contribution_cents"][largest],
            "all_arms_without_lot_return_pct": {
                p: _account(initial, lots, dates, moves, marks, bp, p, omit=largest)["return_pct"] for p in POLICIES}}
    return arms


def weekly(contents, as_of, reserve, *, registered_day=None):
    """Replay only immutable plan bytes from the observation's registration onward."""
    report = {"schema_version": 1, "first_session": START.isoformat(), "as_of": as_of.isoformat(),
              "authority": 0, "market_basis": "four_prior_completed_session_index_closes_reconstructed_from_241_minute_bars",
              "market_capture_time": "not_recorded_in_daily_reconstruction", "status": "not_started", "reasons": [], "coverage": {}, "costs": {}}
    if as_of < START:
        return report
    try:
        paths = (CALENDAR, DAILY, HOLDINGS, POSITIONS, TRADES)
        report["source_sha256"] = {p: hashlib.sha256(contents[p]).hexdigest() for p in paths if p in contents}
        calendar = open_dates(json.loads(contents[CALENDAR]), as_of)
        _check(calendar and ANCHOR in calendar, "invalid_exchange_calendar")
        dates = [d for d in calendar if START.isoformat() <= d <= as_of.isoformat()]
        if not dates:
            report["status"] = "evidence_gap"
            report["reasons"].append("no_forward_session_in_frozen_calendar")
            return report
        closed = {r["day"] for r in reserve["sessions"] if r["status"] == "exchange_closed"}
        for i in range((as_of - dt.date.fromisoformat(dates[-1])).days):
            d = as_of - dt.timedelta(days=i)
            if d.weekday() < 5 and d.isoformat() not in closed:
                report["reasons"].append("unproved_calendar_tail:" + d.isoformat())
        markets = _market(contents, calendar, dates)
        snapshots = _snapshots(contents, dates)
        initial, lots, moves, marks, gaps = _inputs(contents, dates, snapshots, reserve, markets)
        report["reasons"].extend(gaps)
        report["reasons"].extend("unproved_original_population:" + r["day"] for r in reserve["mode_return_screen_gaps"])
        signals = [r for r in reserve["mode_return_lots"] if r["decision"] == "cash"]
        coverage = {"original_buys": len(lots), "mode_cash_signals": len(signals),
                    "mode_windows": len({(s["mode"], s["mode_state_window"], s["mode_evidence_latest_date"]) for s in signals}),
                    "trigger_dates": sorted({r["entry_date"] for r in signals}),
                    "market_by_mode": dict(Counter(lot["market"] + "/" + lot["decision"] for lot in lots.values())),
                    "unknown_mode": sum(lot["decision"] == "unknown" for lot in lots.values())}
        if coverage["unknown_mode"] or any(lot["market"] == "unknown" for lot in lots.values()):
            report["reasons"].append("unresolved_market_or_mode_on_original_buy")
        report.update(coverage=coverage, initial_cash_cents=initial, markets=markets, lots=lots,
                      costs={name: _economics(initial, lots, dates, moves, marks, bp) for name, bp in COST_BP.items()})
        if registered_day is not None:
            registered_day = day(registered_day)
            # Hold every original ticket through registration. Later orders see
            # the cash this actual pre-registration path would have left them.
            forward = {k: {**lot, "decision": "keep"} if lot["date"] <= registered_day else lot for k, lot in lots.items()}
            post = {}
            for name, bp in COST_BP.items():
                if any(lot["date"] <= registered_day and lot["decision"] == "cash" for lot in lots.values()):
                    arm = _economics(initial, forward, dates, moves, marks, bp, ("original", "mode_cash"))["mode_cash"]
                else:
                    arm = report["costs"][name]["mode_cash"]
                post[name] = {"mode_cash": arm}
            report["post_registration"] = {"registered_day": registered_day, "costs": post}
        report["status"] = "evidence_gap" if report["reasons"] else "observed" if lots else "zero_opportunity"
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError) as exc:
        report["status"] = "evidence_gap"
        report["reasons"].append(str(exc))
    return report


def render(report):
    if not report or report["status"] == "not_started":
        return []
    lines = ["", "### 模式与指数留现金的前瞻资金对照", "",
             f"- 状态 {report['status']}，原买入 {report['coverage'].get('original_buys', '待核')} 笔，"
             f"非正模式窗口 {report['coverage'].get('mode_windows', '待核')} 个。"]
    for cost, arms in report["costs"].items():
        cells = [f"{arms[p]['return_pct']:+.2f}%" if arms[p]["return_pct"] is not None else "估值缺失" for p in POLICIES]
        lines.append(f"- {cost} 下原单、模式留现金、指数弱留现金和指数弱减半的累计净收益依次为 " + "、".join(cells) + "。")
        base, mode = arms["original"], arms["mode_cash"]
        if "avoided_loss_cents" in mode:
            saved = mode["avoided_loss_cents"] / 100
            missed = mode["forgone_gain_cents"] / 100
            dd = mode["max_drawdown_pct"]
            drop = mode.get("delta_ex_best_pp")
            comparison = f"恢复最有利信号日后较原单 {drop:+.2f} 点" if drop is not None else "尚无可核的去最佳日差额"
            risk = f"最大回撤 {dd:.2f}%" if dd is not None else "最大回撤待补收盘估值"
            lines.append(f"  模式规则在已退出的直接变更单少亏 {saved:.2f} 元、少赚 {missed:.2f} 元；{comparison}，{risk}。")
        winner = base.get("largest_weak_positive_winner")
        if winner:
            lines.append(f"  指数弱且模式正的最大已实现赢家 {winner['lot']}，原单净赚 "
                         f"{winner['original_gain_cents'] / 100:.2f} 元。各臂共同去掉该股的资金复算见原表。")
    if report["reasons"]:
        lines.append("- 待核 " + "、".join(report["reasons"]) + "。")
    return lines
