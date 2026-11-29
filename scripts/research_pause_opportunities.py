"""Track the cash alternative to unpausing only Paper B's Book A loss sensor.

Run inside the existing post-close research owner. Reads original Paper receipts;
only writes run-specific research evidence. No order or risk-policy entry point.
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import json
import math
from datetime import date, datetime
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from pathlib import Path

from research_forward_quotes import CHINA, bar, close_guard, now

from xiaocao.api.errors import XiaocaoError
from xiaocao.kol.publication import canonical_sha256
from xiaocao.live import kol_policy
from xiaocao.live import paper_decision_support as support
from xiaocao.live.morning_bundle import inspect_bundle
from xiaocao.live.paper_entry_cost import (
    CONSERVATIVE_COST_BASIS,
    verified_first_minute_high,
)
from xiaocao.utils.atomic_files import atomic_write

ROOT = Path(__file__).resolve().parents[1]
FIRST = "2026-11-30"
PICK = "mode_exec_star"
COSTS = {
    "normal": {"slippage_bp": 5, "participation_bp": 100},
    "stress": {"slippage_bp": 15, "participation_bp": 25},
}
PROTOCOL = {
    "version": "paper-b-pause-opportunities-v1",
    "authority": 0,
    "first_session": FIRST,
    "funding": "Seed both paths once with original B cash at first evidenced paused entry; no deposits. Cap each day's buys by original cash and free shadow cash before close exits.",
    "entry": "Only remove kill_factor=0. Keep other original gates, lots, KOL/risk caps and first-minute HIGH benchmark. Integer lots; same-name open shadow holdings block another buy.",
    "exit": "Earliest supported next-session-or-later close, volume capped, retain remainder. No limit-down sale without 15:00 standing bid depth.",
    "comparison": "Idle cash; normal and stress kept separate. Matched returns only for fully liquidated cohorts. Missing observation never a zero-profit outcome.",
    "costs": COSTS,
    "commission_per_side": "0.0003 min CNY 5",
    "sell_stamp": "0.0005",
    "transfer_per_side": "0.00001",
    "review": "At 10 matured entry dates diagnose; at >=20 across two non-overlapping periods review stress results, drawdown, excluding best cohort, exposure and source gaps. No automatic risk change.",
}


def require(test, message):
    if not test:
        raise ValueError(message)


def folder(root):
    return Path(root) / "output/research/pause_opportunities"


def freeze(path, data):
    document = dict(data, sha256=canonical_sha256(data))
    atomic_write(
        path,
        (
            json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False)
            + "\n"
        ).encode(),
        immutable=True,
    )
    return document


def read(path):
    data = json.loads(path.read_bytes())
    require(
        data["sha256"]
        == canonical_sha256({k: v for k, v in data.items() if k != "sha256"}),
        "research document changed",
    )
    return data


def register(root, stamp):
    target = folder(root) / "registration.json"
    if target.exists():
        result = read(target)
        require(result["protocol"] == PROTOCOL, "pause study registration differs")
        return result
    require(
        stamp.tzinfo is not None and stamp.astimezone(CHINA).date().isoformat() < FIRST,
        "registration must precede natural observations",
    )
    return freeze(target, {"registered_at": stamp.isoformat(), "protocol": PROTOCOL})


def cents(value):
    return int((D(str(value)) * 100).quantize(D(1), rounding=ROUND_HALF_UP))


def cash_amount(qty, price, buy):
    gross = cents(D(qty) * D(str(price)))

    def rounded(rate):
        return int((D(gross) * D(rate)).quantize(D(1), rounding=ROUND_HALF_UP))

    fee = (
        max(500, rounded(".0003"))
        + rounded(".00001")
        + (0 if buy else rounded(".0005"))
    )
    return (gross + fee if buy else gross - fee), fee


def quote_number(value, label):
    try:
        number = D(str(value))
    except ArithmeticError as exc:
        raise ValueError(label) from exc
    require(number.is_finite(), label)
    return number


def entry_liquidity(evidence, high):
    """A one-price upper-limit minute needs visible offers within that minute."""
    raw = evidence["raw_bar"]
    quotes = [point["raw_quote"] for point in evidence["opening_high_proof"]["observations"]]
    high = D(str(high))
    low = D(str(raw["low"]))
    bands = [r.get("upPrice") for r in quotes]
    if all(v is None for v in bands):
        require(low < high, "upper limit unproved for one-price minute")
        # At least one lower print existed. Preserve the only evidenced price and
        # charge the entire modeled slippage in cash when no upper bound survives.
        return {"upper": None}
    upper = quote_number(bands[0], "opening upper limit missing")
    require(high <= upper and all(
        quote_number(v, "opening upper limit missing") == upper for v in bands
    ), "opening upper limit inconsistent with bracket")
    liquidity = {"upper": float(upper)}
    if low < upper:
        return liquidity
    # prove_cumulative_high required a final post-boundary observation preceded
    # by the original pre-boundary observations. Use only the in-minute book.
    last_inside = quotes[-2]
    offers = quote_number(last_inside.get("sellVol1"), "upper-limit offer depth missing")
    require(offers >= 0 and offers == offers.to_integral_value(), "invalid upper-limit offer size")
    if offers:
        require(quote_number(last_inside.get("sellPrice1"), "upper-limit offer price missing") == upper,
                "invalid upper-limit offer price")
    liquidity["offer_shares"] = int(offers)
    return liquidity


def verify_entry(slot, day):
    code = slot["code"]
    original = slot.get("paused_entry") or {}
    evidence = original.get("cost_evidence") or {}
    require(
        original.get("basis") == CONSERVATIVE_COST_BASIS
        and original.get("eligibility_basis")
        and evidence.get("status") == "verified",
        "original entry price or eligibility evidence missing",
    )
    when = datetime.fromisoformat(evidence["observed_at"])
    require(
        when.tzinfo is not None
        and when.astimezone(CHINA).date().isoformat() == day
        and when.astimezone(CHINA).hour < 15,
        "entry evidence outside original session",
    )
    raw = evidence["raw_bar"]
    px, verified = verified_first_minute_high(
        {
            "source": "xiaocao_api",
            "raw_minute_rows": [raw],
            "opening_high_proof": evidence["opening_high_proof"],
        },
        code=code,
        trade_date=day,
        start_hhmm="0930",
        end_hhmm="0931",
        observed_at=when,
    )
    require(
        px
        and px == original["price"]
        and verified["raw_bar_sha256"] == evidence["raw_bar_sha256"]
        and verified["opening_high_proof_sha256"]
        == evidence["opening_high_proof_sha256"],
        "first-minute proof mismatch",
    )
    return {
        "price": px,
        "minute_shares": int(raw["vol"]),
        **entry_liquidity(evidence, px),
        "evidence": evidence,
        "eligibility_basis": original["eligibility_basis"],
    }


def opening(root, day):
    claim = support.read_consumption(root, day, PICK)
    result = support.read_consumption_result(root, day, PICK)
    require(claim and result, "missing original Paper consumption or terminal")
    require(
        all(
            r["date"] == day
            and r["pick"] == PICK
            and r["runtime"] == "paper"
            and r["book"] == "B"
            for r in (claim, result)
        ),
        "wrong consumption identity",
    )
    bundle = inspect_bundle(Path(root) / "output/live", day)
    adj = claim.get("strategy_adjudication") or {}
    binding = adj.get("freeze") or {}
    require(
        bundle.get("status") == "ready"
        and claim["snapshot_sha256"]
        == binding.get("snapshot_raw_sha256")
        == bundle["snapshot_raw_sha256"]
        and binding.get("checkpoint_sha256") == bundle["checkpoint_sha256"],
        "original strategy freeze unavailable or mismatched",
    )
    published = datetime.fromisoformat(bundle["published_at"])
    require(
        published.tzinfo is not None
        and published.astimezone(CHINA).date().isoformat() == day
        and published.astimezone(CHINA).strftime("%H%M") < "0930",
        "original pre-open publication is unproved",
    )
    rows = {r["code"]: r for r in adj["rows"]}
    obs = {
        "consumption_sha256": claim["receipt_sha256"],
        "result_sha256": result["receipt_sha256"],
        "checkpoint_sha256": bundle["checkpoint_sha256"],
        "strategy_codes": adj["strategy_codes"],
        "baseline_codes": claim["baseline_codes"],
        "reason": claim["reason"],
        "orders": [],
        "gaps": [],
    }
    if claim["reason"] == "ALL_FILL_GUARDS_SKIPPED":
        path = Path(root) / "output/live/paper_skips.jsonl"
        rejected = [
            r
            for r in (
                json.loads(line)
                for line in path.read_text().splitlines()
                if line.strip()
            )
            if r.get("date") == day and r.get("source") == "auto:" + PICK
        ]
        obs["original_rejections"] = [
            {
                "code": r["code"],
                "reason": r["reason"],
                "record_sha256": canonical_sha256(r),
            }
            for r in rejected
        ]
        if not rejected or not set(obs["strategy_codes"]) <= {
            r["code"] for r in rejected
        }:
            obs["gaps"].append("missing original entry rejections")
        if any(
            r["reason"]
            not in {
                "LIMIT_NOT_REACHED",
                "LIMIT_DOWN_BUY_BLOCKED",
                "LIMIT_UP_BUY_BLOCKED",
                "SUSPENDED",
                "INSTRUMENT_INELIGIBLE",
            }
            for r in rejected
        ):
            obs["gaps"].append("unproved entry eligibility in original rejection")
    if result.get("entry_source_failures") or result["status"] in (
        "source_blocked",
        "bought_source_blocked",
    ):
        obs["gaps"].append("original entry-source coverage incomplete")
    if claim["reason"] != "POLICY_APPLIED":
        known = {
            "NO_ELIGIBLE_STAR_E",
            "ALL_FILL_GUARDS_SKIPPED",
            "QUALITY_LEFT_ALL_SLOTS_CASH",
            "EXPOSURE_BUDGET_EXHAUSTED",
            "NO_NEW_BUYABLE_STAR_E",
        }
        require(
            not claim["slots"]
            and result["status"] in ("no_buy", "source_blocked")
            and not result["entries"],
            "inconsistent zero-entry evidence",
        )
        obs["status"] = (
            "no_baseline" if claim["reason"] in known and not obs["gaps"] else "unknown"
        )
        if obs["status"] == "unknown":
            obs["gaps"].append(claim["reason"])
        return obs
    slots = claim["slots"]
    require(
        [s["code"] for s in slots] == obs["baseline_codes"]
        and len({s["code"] for s in slots}) == len(slots),
        "baseline slot set inconsistent",
    )
    if not slots:
        require(
            not result["entries"] and result["status"] == "no_buy",
            "empty baseline with entries",
        )
        return {**obs, "status": "no_baseline"}
    factors = {float(s["kill_factor"]) for s in slots}
    require(len(factors) == 1 and factors <= {0.0, 0.5, 1.0}, "unproved Book A sensor")
    if factors != {0.0}:
        return {**obs, "status": "not_paused"}
    risk = claim["risk_receipt"]
    require(
        result["status"] in ("no_buy", "source_blocked")
        and result["buy_count"] == 0
        and not result["entries"]
        and all(s["final_shares"] == 0 for s in slots),
        "paused result not verified",
    )
    obs["status"] = "paused"
    val = risk.get("valuation") or {}
    risk_cap = float(risk["deploy_factor"])
    require(
        math.isfinite(risk_cap)
        and 0 <= risk_cap <= 1
        and risk["account_id"] == "paper:B",
        "unsupported risk evidence",
    )
    if risk_cap:
        require(
            val.get("account_equation_reconciled") is True
            and val.get("account_id") == "paper:B"
            and val["cash"] >= 0
            and datetime.fromisoformat(val["observed_at"])
            .astimezone(CHINA)
            .date()
            .isoformat()
            == day,
            "no original deployable cash evidence",
        )
        obs["original_cash_cents"] = cents(val["cash"])
    obs["independent_risk_factor"] = risk_cap
    for slot in slots:
        code = slot["code"]
        adjustment = kol_policy.buy_adjustment(claim["kol_decision"], code)
        require(
            code in rows
            and slot["risk_receipt_sha256"] == risk["receipt_sha256"]
            and slot["risk_deploy_factor"] == risk_cap
            and adjustment["scale"] == slot["kol_scale"],
            "original non-sensor risk or KOL cap mismatch",
        )
        n = slot["baseline_shares"]
        require(type(n) is int and n > 0 and n % 100 == 0, "invalid baseline quantity")
        cap = min(D(str(adjustment["scale"])), D(str(risk_cap)))
        qty = 0 if adjustment["skip"] else 100 * int(D(n) * cap / 100)
        item = {
            "code": code,
            "mode": rows[code].get("mode"),
            "baseline_shares": n,
            "shares": qty,
            "kol_scale": adjustment["scale"],
            "kol_skip": adjustment["skip"],
        }
        if qty:
            try:
                item.update(verify_entry(slot, day))
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                item["missing"] = str(exc)
                obs["gaps"].append(code + ": " + str(exc))
        obs["orders"].append(item)
    return obs


def new_account():
    return {"initial": None, "cash": 0, "lots": [], "realized": 0, "fees": 0}


def price_after_slip(price, bp):
    return D(cents(D(str(price)) * (1 + D(bp) / 10000))) / 100


def transact(account, source, day, quotes, cost):
    trades = []
    available = min(account["cash"], source.get("original_cash_cents", 0))
    # Opening purchases use start-of-session cash, never that afternoon's proceeds.
    for slot in source["orders"]:
        if not slot["shares"] or slot.get("missing"):
            continue
        code = slot["code"]
        if any(lot["code"] == code for lot in account["lots"]):
            trades.append({"code": code, "status": "existing_shadow_lot"})
            continue
        stressed_px = price_after_slip(slot["price"], cost["slippage_bp"])
        upper = slot.get("upper")
        px = min(stressed_px, D(str(slot["price"] if upper is None else upper)))
        # Slippage above a tradable price is research impact, not a fill above
        # the exchange limit. Commission, transfer and stamp use actual notional.
        impact_per_share = cents(stressed_px - px)
        qty = min(
            slot["shares"],
            slot.get("offer_shares", slot["shares"]) // 100 * 100,
            100 * (slot["minute_shares"] * cost["participation_bp"] // 1000000),
        )
        while qty and cash_amount(qty, px, True)[0] + qty * impact_per_share > available:
            qty -= 100
        if not qty:
            reason = ("upper_limit_no_executable_offer_lot" if slot.get("offer_shares", 100) < 100
                      else "cash_or_volume_below_one_lot")
            trades.append({"code": code, "status": reason})
            continue
        spent, fee = cash_amount(qty, px, True)
        impact = qty * impact_per_share
        spent += impact
        available -= spent
        account["cash"] -= spent
        account["fees"] += fee
        account["lots"].append(
            {"entry": day, "code": code, "shares": qty, "basis": spent}
        )
        trades.append(
            {
                "entry": day,
                "code": code,
                "status": "buy",
                "shares": qty,
                "px": str(px),
                "cost": spent,
                "fee": fee,
                "impact_cents": impact,
            }
        )
    remaining = []
    for lot in account["lots"]:
        code, n = lot["code"], lot["shares"]
        quote = quotes.get(code) or {}
        if lot["entry"] < day and quote.get("sellable"):
            px = max(
                D(str(quote["down"])),
                price_after_slip(quote["trade"], -cost["slippage_bp"]),
            )
            capacity = quote["vol"] * cost["participation_bp"] // 10000
            if quote["trade"] <= quote["down"]:
                capacity = min(capacity, quote["bid_shares"])
            qty = int(min(n, capacity) // 100) * 100
            if qty:
                proceeds, fee = cash_amount(qty, px, False)
                basis = (lot["basis"] * qty + n // 2) // n
                pnl = proceeds - basis
                account["cash"] += proceeds
                account["fees"] += fee
                account["realized"] += pnl
                trades.append(
                    {
                        "entry": lot["entry"],
                        "code": code,
                        "status": "sell",
                        "shares": qty,
                        "px": str(px),
                        "pnl": pnl,
                        "proceeds": proceeds,
                        "fee": fee,
                    }
                )
                lot = {**lot, "shares": n - qty, "basis": lot["basis"] - basis}
        if lot["shares"]:
            remaining.append(lot)
    account["lots"] = remaining
    require(account["cash"] >= 0, "unfunded modeled purchase")
    marks = []
    for lot in remaining:
        quote = quotes.get(lot["code"]) or {}
        if quote.get("trade"):
            px = price_after_slip(quote["trade"], -cost["slippage_bp"])
            marks.append(cash_amount(lot["shares"], px, False)[0])
    nav = account["cash"] + sum(marks) if len(marks) == len(remaining) else None
    return trades, nav


def closing_quote(client, code, day):
    point = bar(client, code, day, "1500")
    require(point is not None, "closing minute missing")
    guard = close_guard(client, code, day, include_bid_price=True)
    require(guard, "dated closing status missing")
    down = quote_number(guard.get("down"), "closing price band missing")
    upper = quote_number(guard.get("upper"), "closing price band missing")
    trade = quote_number(point["trade"], "closing trade missing")
    require(0 < down < upper and down <= trade <= upper, "closing trade outside valid price band")
    volume = quote_number(point["vol"], "closing volume missing")
    require(volume >= 0 and volume == volume.to_integral_value(), "invalid closing volume")
    # Only the 15:00 book can support an exit at the exact down limit.
    if trade == down:
        depth = quote_number(guard.get("bid_shares"), "exact closing-minute depth missing at down limit")
        require(depth >= 0 and depth == depth.to_integral_value(), "invalid closing bid size")
        bid = quote_number(guard.get("bid_price"), "closing bid price missing")
        require((depth == 0 and bid == 0) or down <= bid <= upper,
                "closing bid price inconsistent with standing depth")
        guard = {**guard, "bid_shares": int(depth), "bid_price": float(bid)}
    return {**point, **guard, "trade": float(trade), "upper": float(upper), "down": float(down),
            "vol": int(volume), "sellable": volume > 0}


def journal(root):
    base = folder(root)
    reg = read(base / "registration.json")
    require(reg["protocol"] == PROTOCOL, "protocol mismatch")
    records = []
    last = reg["sha256"]
    for path in sorted((base / "days").glob("*.json")):
        rec = read(path)
        require(
            rec["day"] == path.stem and rec["previous"] == last,
            "pause study chain mismatch",
        )
        records.append(rec)
        last = rec["sha256"]
    return reg, records


def observe(root, day, sessions, client, *, clock=now):
    stamp = clock()
    require(stamp.tzinfo is not None, "aware natural observation time required")
    stamp = stamp.astimezone(CHINA)
    require(
        day == stamp.date().isoformat() and stamp.hour >= 15 and day >= FIRST,
        "natural post-close date required",
    )
    ds = sorted({str(d) for d in sessions})
    require(
        day in ds
        and all(date.fromisoformat(d).isoformat() == d and d <= day for d in ds),
        "current session not in certified exchange calendar",
    )
    base = folder(root)
    with (base / "observer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reg, records = journal(root)
        if records and day == records[-1]["day"]:
            return records[-1]
        prior = records[-1] if records else None
        require(not prior or prior["day"] < day, "out of order observation")
        anchor = prior["day"] if prior else reg["registered_at"][:10]
        require(ds[0] <= anchor, "calendar does not cover previous observation")
        gaps = ["missed_session:" + d for d in ds if anchor < d < day and d >= FIRST]
        try:
            source = opening(root, day)
        except (KeyError, TypeError, ValueError, OSError, ArithmeticError) as exc:
            source = {"status": "unknown", "orders": [], "gaps": [str(exc)]}
        gaps.extend(source["gaps"])
        accounts = (
            copy.deepcopy(prior["accounts"])
            if prior
            else {name: new_account() for name in COSTS}
        )
        available = source.get("original_cash_cents")
        if available is not None and any(q["shares"] > 0 for q in source["orders"]):
            for a in accounts.values():
                if a["initial"] is None:
                    a["initial"] = a["cash"] = available
        codes = {lot["code"] for a in accounts.values() for lot in a["lots"]}
        codes.update(
            q["code"] for q in source["orders"] if q["shares"] and not q.get("missing")
        )
        quotes, quote_errors = {}, {}
        for code in sorted(codes):
            try:
                quotes[code] = closing_quote(client, code, day)
            except (
                XiaocaoError,
                OSError,
                TypeError,
                ValueError,
                KeyError,
                ArithmeticError,
            ) as exc:
                quote_errors[code] = str(exc)
                gaps.append(code + ": " + str(exc))
        trades, marks = {}, {}
        for name, account in accounts.items():
            trades[name], marks[name] = transact(
                account, source, day, quotes, COSTS[name]
            )
        receipt = {
            "day": day,
            "observed_at": clock().isoformat(),
            "previous": prior["sha256"] if prior else reg["sha256"],
            "source": source,
            "gaps": gaps,
            "quotes": quotes,
            "quote_errors": quote_errors,
            "trades": trades,
            "accounts": accounts,
            "net_liquidation_marks": marks,
        }
        return freeze(base / "days" / (day + ".json"), receipt)


def status(root):
    reg, records = journal(root)
    out = {
        "registration_sha256": reg["sha256"],
        "registered_at": reg["registered_at"],
        "through": records[-1]["day"] if records else None,
        "sessions": len(records),
        "paused_slot_days": sum(r["source"]["status"] == "paused" for r in records),
        "coverage_gaps": {r["day"]: r["gaps"] for r in records if r["gaps"]},
        "arms": {},
        "authority": 0,
    }
    for name in COSTS:
        a = records[-1]["accounts"][name] if records else new_account()
        pnl, opened, incurred = {}, set(), set()
        for r in records:
            if r["gaps"]:
                incurred.add(r["day"])
            for t in r["trades"][name]:
                if t["status"] == "buy":
                    opened.add(t["entry"])
                if t["status"] == "sell":
                    pnl[t["entry"]] = pnl.get(t["entry"], 0) + t["pnl"]
        outstanding = {lot["entry"] for lot in a["lots"]}
        no_fills = [
            r["day"]
            for r in records
            if r["day"] not in opened
            and r["source"]["status"] == "paused"
            and not r["gaps"]
            and any(o["shares"] > 0 for o in r["source"]["orders"])
        ]
        # A missing intermediate session/close can change the exit and subsequent
        # available capital. Keep modeled closes visible, but never promote this
        # path to a completed counterfactual after its first unresolved event.
        first_gap = min(incurred, default=None)
        last_sale = {
            t["entry"]: r["day"]
            for r in records
            for t in r["trades"][name]
            if t["status"] == "sell"
        }
        closed = sorted(
            d
            for d in opened - outstanding
            if first_gap is None or last_sale[d] < first_gap
        )
        values = [pnl[d] for d in closed]
        # New, fully observed cohorts can still inform a weekly diagnosis after
        # an earlier missing receipt, conditional on the funded path we observed.
        later_pairs = {
            d: pnl[d]
            for d in sorted(opened - outstanding - set(closed))
            if not any(d <= unknown <= last_sale[d] for unknown in incurred)
        }
        nav = records[-1]["net_liquidation_marks"][name] if records else None
        peak, drawdown = a["initial"], 0
        for r in records:
            mark = r["net_liquidation_marks"][name]
            if peak and mark is not None and r["accounts"][name]["initial"] is not None:
                peak = max(peak, mark)
                drawdown = max(drawdown, peak - mark)
        half = len(values) // 2
        split = [sum(values[:half]), sum(values[half:])] if half else None
        out["arms"][name] = {
            "first_uncertain_observation": first_gap,
            "later_matched_cohorts_conditional_on_observed_cash_cents": later_pairs,
            "half_period_net_cents": split,
            "cash_control_cents": a["initial"],
            "shadow_cash_cents": a["cash"],
            "open_lots": a["lots"],
            "modeled_realized_cents": a["realized"],
            "closed_cohort_days": len(values),
            "verified_zero_fill_dates": no_fills,
            "settled_opportunity_days_including_zero_fills": len(values)
            + sum(first_gap is None or d < first_gap for d in no_fills),
            "closed_cohort_net_cents": sum(values),
            "by_entry_cents": {d: pnl[d] for d in closed},
            "ex_best_cents": sum(values) - max(values) if values else None,
            "positive_days": sum(x > 0 for x in values),
            "fees_cents": a["fees"],
            "observed_max_drawdown_cents": drawdown
            if a["initial"] is not None
            else None,
            "complete_path_mark_minus_cash_cents": nav - a["initial"]
            if a["initial"] is not None and not incurred and nav is not None
            else None,
        }
    stress = out["arms"]["stress"]
    out["next_review"] = (
        "reconcile_evidence"
        if out["coverage_gaps"]
        else "review_at_20_days_no_automatic_resume"
        if stress["closed_cohort_days"] >= 20
        else "diagnose_at_10_days"
        if stress["closed_cohort_days"] >= 10
        else "collect"
    )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    task = parser.add_mutually_exclusive_group(required=True)
    for flag in ("init", "status", "observe"):
        task.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    if args.init:
        register(ROOT, now())
    elif args.observe:
        from xiaocao.api.client import XiaocaoClient
        from xiaocao.config import load_settings
        from xiaocao.live.live_decision_support import calendar_provider

        client = XiaocaoClient(
            base_url=load_settings(None).base_url,
            cache=None,
            retries=0,
            timeout=3,
            minimum_request_interval=0.8,
        )
        stamp = now()
        observe(
            ROOT, stamp.date().isoformat(), calendar_provider(client)(stamp), client
        )
    print(json.dumps(status(ROOT), ensure_ascii=False))
