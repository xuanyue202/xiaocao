"""Observe two equally funded exits of the same sellable APP lot. Never sends orders."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import time
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from live_monitor import _detail_observed_at, _detail_trade_date, _find_code_row
from research_forward_quotes import CHINA, at, now, wait_until

from xiaocao.api.client import XiaocaoClient
from xiaocao.api.errors import ApiError
from xiaocao.live.book_b_live_intraday import BookBLiveDecisionLedger
from xiaocao.live.book_b_live_lifecycle import load_execution_intents
from xiaocao.live.morning_order_wait import TERMINAL
from xiaocao.utils.atomic_files import atomic_write

START = "2026-11-30"
LEGACY_DAY = "2026-11-27"
LEGACY_EVENT = "50c2ddc93fe41875c96a898c9301ee571c14fcd571e1729707480cd9c386a8ae"
LEGACY_BAND_SHA = "4cd93a51a93d3c3a50266625592d0a9f9e456ed5f4d8ed53beb5910fcda6a2cf"
WINDOWS = ("0930", "0945")
RULE = "app-strong-hold-paired-exit-v1"
REASONS = {"NEAR_LIMIT_UP", "LARGE_DAILY_GAIN"}
PROTOCOL = {
    "rule": RULE,
    "authority": 0,
    "first_prospective_session": START,
    "population": "original APP B executable closing discipline pass; sellable owned shares held for either registered reason",
    "counterfactual": "one arm sells at available closing bid, one carries all; both liquidate remaining lots at the same observed later bids",
    "windows": list(WINDOWS),
    "max_quote_age_seconds": 30,
    "execution": "first sampled usable quote per code and window; whole displayed shares shared FIFO per arm, conservative 100-share lots; no repurchase",
    "funding": "same original sellable shares, no new capital; common entry cost cancels; zero interest on cash",
    "costs": {
        "normal_adverse_sell_bp": 0,
        "stress_adverse_sell_bp": 20,
        "commission_bp": 3,
        "minimum_yuan_per_ticket": 5,
        "transfer_bp": 0.1,
        "sell_stamp_bp": 5,
    },
    "review": "weekly by reason; count completed distinct opportunity days, separate historical; 20-day interim and 40-day human review, no automated promotion",
}


def require(test, message):
    if not test:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return json.dumps(
        data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def put(path, data):
    payload = {**data, "digest": digest(encode(data))}
    atomic_write(path, encode(payload), immutable=True)
    return payload


def load(path):
    obj = json.loads(path.read_bytes())
    sig = obj.pop("digest")
    require(digest(encode(obj)) == sig, "study receipt digest mismatch")
    return {**obj, "digest": sig}


def price(value, *, allow_zero=False):
    v = float(value)
    require(
        math.isfinite(v) and (v >= 0 if allow_zero else v > 0), "invalid quote value"
    )
    return v


def shares(value):
    n = price(value, allow_zero=True)
    require(n.is_integer(), "invalid share units")
    return int(n)


def parsed(stamp):
    d = datetime.fromisoformat(stamp)
    require(d.tzinfo is not None, "naive observation time")
    return d.astimezone(CHINA)


def band(value, latest, upper):
    """The legacy large-gain branch could also fire with a missing upper band."""
    if upper is None:
        require(value != "NEAR_LIMIT_UP", "near-limit decision lacks upper price")
        return "large_gain_upper_unverified"
    require(price(latest) <= price(upper), "latest price exceeds reported daily limit")
    near = latest >= upper * 0.997
    require(near == (value == "NEAR_LIMIT_UP"), "inconsistent price band and reason")
    return "near_upper_limit" if near else "large_daily_gain"


def closing(live, day, *, legacy=False):
    state = live / "book_b_live_execution"
    runs = state / "runs/intraday"
    data = (runs / f"{day}-closing.json").read_bytes()
    report = json.loads(data)
    run_id = report["run_id"]
    require(
        re.fullmatch(re.escape(day) + r"-closing-[A-Za-z0-9+_-]+", run_id),
        "invalid original run ID",
    )
    archived = runs / "archive" / (run_id + ".json")
    require(
        archived.read_bytes() == data, "closing terminal differs from original archive"
    )
    require(
        report["trade_date"] == day
        and report["phase"] == "closing"
        and report["route"] == "native-app"
        and report["execute_sells_requested"] is True,
        "not an original APP closing execution",
    )
    account = report["account"]
    require(
        account["trade_date"] == day
        and account["logical_account_id"] == "primary"
        and parsed(account["broker_snapshot_observed_at"]).date().isoformat() == day
        and re.fullmatch(r"[0-9a-f]{64}", account["broker_snapshot_sha256"]),
        "missing APP ownership snapshot",
    )
    rows, lots = report["decisions"], {v["owned_lot_id"]: v for v in account["lots"]}
    require(len(lots) == len(account["lots"]), "duplicate APP lot")
    require(
        not report.get("batch_failure") and not report.get("deferred_monitor_lots"),
        "incomplete original closing coverage",
    )
    receipts = report.get("execution_receipts", [])
    if report["status"] == "no_action":
        require(
            report["reason"] == "NO_OWNED_BOOK_B_LIVE_LOTS" and not lots and not rows and not receipts,
            "unproved zero lots",
        )
    else:
        require(
            (report["status"], bool(receipts)) in {("observed", False), ("executed", True), ("pending", True)}
            and len(rows) == len(lots)
            and {r["owned_lot_id"] for r in rows} == set(lots),
            "incomplete closing decisions",
        )
    # A formal sale in this instrument can consume the same displayed bid.
    # Trace each receipt to its original owned lot before admitting other codes.
    sell_codes = {r["code"] for r in rows if r.get("prior_open_sell_plan_id")}
    # Earlier same-day exits reconciled immediately before this batch may still
    # be working even when the closing strategy chose to hold.
    pending_before_close = [
        r for r in report.get("reconciliation_receipts", []) if r.get("state") not in TERMINAL
    ]
    if receipts or pending_before_close:
        plans = load_execution_intents(state)
        for receipt in [*receipts, *pending_before_close]:
            plan = plans.get(receipt["plan_id"], {})
            require(
                digest(encode(plan)) == receipt["plan_hash"]
                and plan.get("side") == "SELL" and plan.get("trade_date") == day
                and plan.get("book") == "B" and plan.get("environment") == "live"
                and plan.get("logical_account_id") == "primary"
                and plan.get("code") == lots.get(plan.get("owned_lot_id"), {}).get("code")
                and plan.get("owned_lot_id") in lots,
                "closing sell receipt lacks original lot identity",
            )
            sell_codes.add(plan["code"])
    observed = (
        {
            r["event_hash"]: r
            for r in BookBLiveDecisionLedger(
                state / "book_b_live_decisions.jsonl"
            )._rows()
            if r["trade_date"] == day and r["phase"] == "closing"
        }
        if rows
        else {}
    )
    cases, gaps = [], []
    for row in rows:
        require(
            observed.get(row["event_hash"]) == row,
            "decision absent from original APP hash chain",
        )
        lot = lots[row["owned_lot_id"]]
        require(
            row["trade_date"] == day
            and row["book"] == "B"
            and row["environment"] == "live"
            and row["phase"] == "closing"
            and row["logical_account_id"] == "primary"
            and row["broker_snapshot_sha256"] == account["broker_snapshot_sha256"]
            and all(row[k] == lot[k] for k in ("code", "shares", "sellable_shares")),
            "APP lot or decision mismatch",
        )
        reason = row.get("strong_hold_reason")
        if reason == "PRICE_ABOVE_REPORTED_LIMIT":
            gaps.append(
                {
                    "lot": row["owned_lot_id"],
                    "reason": "latest price exceeds reported daily limit",
                }
            )
            continue
        if (
            reason not in REASONS | {"LIMIT_UP_DAY"}
            or row["decision_phase"] != "eod_discipline"
        ):
            continue
        if row["sell_authorized"] or row["triggered"] or row.get("sell_reason"):
            continue
        if not row["sellable_shares"] or lot["entry_date"] >= day:
            continue
        if (
            row.get("prior_open_sell_plan_id")
            or row.get("handoff_block_reason")
            or row.get("sell_block_reason")
            or row["code"] in sell_codes
        ):
            gaps.append(
                {
                    "lot": row["owned_lot_id"],
                    "reason": "existing sell restriction or same-instrument order competes for closing depth",
                }
            )
            continue
        try:
            old = (
                legacy
                and row["event_hash"] == LEGACY_EVENT
                and reason == "LIMIT_UP_DAY"
            )
            require(reason in REASONS or old, "unclassified historical hold reason")
            upper = row.get("market_guard_up_price")
            supplemental_sha = None
            if old:
                source = (
                    live.parent
                    / "research/pause_and_hold_20261129/hold/legacy_upper.json"
                )
                raw = source.read_bytes()
                require(
                    digest(raw) == LEGACY_BAND_SHA, "historical price limits changed"
                )
                doc = json.loads(raw)
                evidence = doc["observation"]
                require(
                    doc["source"] == "second_line_detail_info"
                    and evidence["code"] == row["code"]
                    and _detail_trade_date(evidence) == day
                    and evidence["downPrice"] == row["market_guard_down_price"],
                    "historical price limits lack source identity",
                )
                upper = evidence["upPrice"]
                supplemental_sha = digest(raw)
            group = band(reason, row["latest_price"], upper)
            if reason == "LARGE_DAILY_GAIN":
                require(
                    float(row["market_pct_change"]) >= 9.5,
                    "large-gain price evidence missing",
                )
            stamp, captured = (
                parsed(row["market_guard_observed_at"]),
                parsed(row["recorded_at"]),
            )
            require(
                at(day, "1445") <= captured < at(day, "1457")
                and 0 <= (captured - stamp).total_seconds() <= 30,
                "stale closing quote",
            )
            require(
                re.fullmatch(
                    r"T[0-9]*|NORMAL|TRADING", str(row["market_guard_status"]).upper()
                ),
                "unknown market status",
            )
            bid = price(row["best_bid_price"], allow_zero=True)
            volume = shares(row["best_bid_volume"])
            floor = price(row["market_guard_down_price"])
            require(
                (bid >= floor and (upper is None or bid <= upper))
                or (bid == 0 and volume == 0),
                "invalid closing bid",
            )
            quantity = min(shares(row["shares"]), shares(row["sellable_shares"]))
            cases.append(
                {
                    "id": row["event_hash"],
                    "lot": row["owned_lot_id"],
                    "code": row["code"],
                    "date": day,
                    "family": "historical" if old else "natural",
                    "group": group,
                    "original_reason": reason,
                    "shares": quantity,
                    "latest": row["latest_price"],
                    "up": upper,
                    "down": floor,
                    "bid": bid,
                    "bid_shares": volume,
                    "quoted_at": stamp.isoformat(),
                    "decision_at": captured.isoformat(),
                    "price_band_supplement_sha256": supplemental_sha,
                }
            )
        except (KeyError, TypeError, ValueError, OSError) as exc:
            gaps.append({"lot": row["owned_lot_id"], "reason": str(exc)})
    return {
        "status": "observed",
        "day": day,
        "run_id": run_id,
        "source_sha256": digest(data),
        "decision_rows": len(rows),
        "cases": cases,
        "gaps": gaps,
    }


def register(book, live, stamp):
    root = book / "hold_exit"
    path = root / "registration.json"
    if path.exists():
        check_registration(root)
        return load(path)
    legacy = closing(live, LEGACY_DAY, legacy=True)
    require(
        not legacy["gaps"] and [r["id"] for r in legacy["cases"]] == [LEGACY_EVENT],
        "historical anchor unproved",
    )
    require(
        stamp.astimezone(CHINA) < at(START, "0930"),
        "registration after first observation",
    )
    old = put(root / "closing" / (LEGACY_DAY + ".json"), legacy)
    return put(
        path,
        {
            "protocol": PROTOCOL,
            "registered_at": stamp.isoformat(),
            "legacy_sha256": old["digest"],
        },
    )


def check_registration(root):
    reg = load(root / "registration.json")
    require(
        reg["protocol"] == PROTOCOL
        and reg["legacy_sha256"]
        == load(root / "closing" / (LEGACY_DAY + ".json"))["digest"],
        "study registration or legacy changed",
    )


def net_sell(qty, bid, floor, stress):
    q, px = Decimal(qty), Decimal(str(bid))
    if stress:
        px = max(
            Decimal(str(floor)),
            (px * Decimal(".998")).quantize(Decimal(".01"), rounding=ROUND_HALF_UP),
        )
    gross = q * px

    def fen(x):
        return x.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)

    fee = (
        max(Decimal(5), fen(gross * Decimal(".0003")))
        + fen(gross * Decimal(".00001"))
        + fen(gross * Decimal(".0005"))
    )
    return {
        "shares": qty,
        "price": float(px),
        "gross_cents": int(fen(gross) * 100),
        "fee_cents": int(fee * 100),
        "net_cents": int(fen(gross - fee) * 100),
    }


def allocate(arm, quote, remaining_depth, slot, day):
    """Only displayed depth is available; exact odd-lot leftovers may liquidate whole."""
    q = min(arm["remaining"], remaining_depth)
    if q < arm["remaining"]:
        q = q // 100 * 100
    if q <= 0:
        return remaining_depth
    arm["remaining"] -= q
    trade = {
        k: net_sell(q, quote["bid"], quote["down"], k == "stress")
        for k in ("normal", "stress")
    }
    arm["tickets"].append(
        {"day": day, "slot": slot, "quote_at": quote["quoted_at"], **trade}
    )
    return remaining_depth - q


def quote_at(client, code, day, slot, clock):
    before = clock()
    raw = client.second_line_detail_info(code)
    after = clock()
    start = at(day, slot)
    require(
        start <= before <= after < start + timedelta(minutes=1),
        "opening quote request outside window",
    )
    row = _find_code_row(raw, code)
    require(
        row and row.get("code", code) == code and _detail_trade_date(row) == day,
        "quote security or date mismatch",
    )
    quoted = _detail_observed_at(row, day)
    require(
        quoted and start <= quoted <= after and (after - quoted).total_seconds() <= 30,
        "stale opening quote",
    )
    upper, lower = price(row["upPrice"]), price(row["downPrice"])
    bid, volume = price(row["buyPrice1"], allow_zero=True), shares(row["buyVol1"])
    require(
        re.fullmatch(r"T[0-9]*|NORMAL|TRADING", str(row.get("tradeStatus")).upper())
        and upper > lower
        and ((lower <= bid <= upper) or (bid == 0 and volume == 0)),
        "opening market/price limits unproved",
    )
    return {
        "code": code,
        "bid": bid,
        "bid_shares": volume,
        "up": upper,
        "down": lower,
        "quoted_at": quoted.isoformat(),
        "requested_at": before.isoformat(),
        "received_at": after.isoformat(),
        "source": raw,
        "source_sha256": digest(encode(raw)),
    }


def empty_arm(quantity):
    return {"remaining": quantity, "tickets": []}


def simulate(root, as_of):
    check_registration(root)
    calendar = {LEGACY_DAY}
    for path in sorted((root / "calendar").glob("*.json")):
        if path.stem <= as_of:
            rec = load(path)
            require(rec["day"] == path.stem, "wrong calendar file")
            calendar.update(d for d in rec["sessions"] if START <= d <= as_of)
    cases, gaps, excluded = [], [], []
    enrolled_lots = set()
    for day in sorted(d for d in calendar if d <= as_of):
        for slot in WINDOWS if day != LEGACY_DAY else ():
            active = [
                c for c in cases if any(c[a]["remaining"] for a in ("close", "carry"))
            ]
            if not active:
                continue
            path = root / "quotes" / day / (slot + ".json")
            captured = load(path) if path.exists() else {}
            require(
                not captured or (captured["day"], captured["slot"]) == (day, slot),
                "wrong opening receipt",
            )
            depth = {}
            for case in active:
                code = case["code"]
                q = captured.get("quotes", {}).get(code)
                if q is None:
                    issue = {
                        "day": day,
                        "slot": slot,
                        "code": code,
                        "reason": captured.get("errors", {}).get(
                            code, "missing scheduled opening quote"
                        ),
                    }
                    if issue not in gaps:
                        gaps.append(issue)
                    case["coverage_gap"] = True
                    continue
                require(
                    q["code"] == code
                    and digest(encode(q["source"])) == q["source_sha256"],
                    "corrupt quote identity",
                )
                for arm in ("close", "carry"):
                    key = (code, arm)
                    available = depth.setdefault(key, q["bid_shares"])
                    depth[key] = allocate(case[arm], q, available, slot, day)
        orig = root / "closing" / (day + ".json")
        repaired = root / "reconciled_closing" / (day + ".json")
        path = repaired if repaired.exists() else orig
        if not path.exists():
            gaps.append(
                {
                    "day": day,
                    "phase": "closing",
                    "reason": "closing receipt unavailable",
                }
            )
            continue
        closing_receipt = load(path)
        require(closing_receipt["day"] == day, "wrong closing receipt")
        gaps.extend({"day": day, **g} for g in closing_receipt.get("gaps", []))
        remaining, current_quote = {}, {}
        for row in sorted(
            closing_receipt.get("cases", []), key=lambda r: (r["lot"], r["id"])
        ):
            # Neither arm repurchases the lot after sale.
            if row["lot"] in enrolled_lots:
                excluded.append(
                    {
                        "id": row["id"],
                        "day": day,
                        "lot": row["lot"],
                        "reason": "original_lot_already_enrolled",
                    }
                )
                continue
            require(row["date"] == day, "closing evidence date mismatch")
            case = {
                **row,
                "close": empty_arm(row["shares"]),
                "carry": empty_arm(row["shares"]),
                "coverage_gap": False,
            }
            code = row["code"]
            displayed = (row["bid"], row["bid_shares"], row["quoted_at"])
            if current_quote.setdefault(code, displayed) != displayed:
                gaps.append(
                    {
                        "day": day,
                        "code": code,
                        "reason": "inconsistent closing depth across lots",
                    }
                )
                continue
            available = remaining.setdefault(code, row["bid_shares"])
            remaining[code] = allocate(case["close"], row, available, "closing", day)
            cases.append(case)
            enrolled_lots.add(row["lot"])
    families = {}
    for case in cases:
        case["complete"] = not (
            case["close"]["remaining"] or case["carry"]["remaining"]
        )
        case["delta_yuan"] = {}
        for cost in ("normal", "stress"):
            carry_net = sum(t[cost]["net_cents"] for t in case["carry"]["tickets"])
            close_net = sum(t[cost]["net_cents"] for t in case["close"]["tickets"])
            case["delta_yuan"][cost] = (
                (carry_net - close_net) / 100
                if case["complete"] and not case["coverage_gap"]
                else None
            )

    def summarize(rows):
        eligible = [c for c in rows if c["delta_yuan"]["normal"] is not None]
        return {
            "cases": len(rows),
            "unique_lots": len({c["lot"] for c in rows}),
            "completed": sum(c["complete"] for c in rows),
            "matched": len(eligible),
            "matched_days": len({c["date"] for c in eligible}),
            "open": sum(not c["complete"] for c in rows),
            "with_missing_windows": sum(c["coverage_gap"] for c in rows),
            "zero_closing_capacity": sum(
                not any(t["slot"] == "closing" for t in c["close"]["tickets"])
                for c in rows
            ),
            **{
                cost + "_delta_yuan": round(
                    sum(c["delta_yuan"][cost] for c in eligible), 2
                )
                if eligible
                else None
                for cost in ("normal", "stress")
            },
        }

    for name in ("historical", "natural"):
        rows = [c for c in cases if c["family"] == name]
        families[name] = {
            **summarize(rows),
            "by_reason": {
                g: summarize([c for c in rows if c["group"] == g])
                for g in sorted({c["group"] for c in rows})
            },
        }
    if as_of >= START and max(calendar) < as_of:
        d = date.fromisoformat(max(calendar)) + timedelta(days=1)
        while d.isoformat() <= as_of:
            if d.weekday() < 5 and d.isoformat() >= START:
                gaps.append(
                    {
                        "day": d.isoformat(),
                        "reason": "exchange-session coverage not yet witnessed",
                    }
                )
                break
            d += timedelta(days=1)
    return {
        "protocol": RULE,
        "authority": 0,
        "delta_measure": "net cash sale proceeds: carry minus close, after modeled fees; "
                         "cash dividends, stock distributions and rights entitlements are unverified and excluded",
        "as_of": as_of,
        "calendar_through": max(calendar),
        "families": families,
        "cases": cases,
        "gaps": gaps,
        "excluded_overlaps": excluded,
    }


def status(book, as_of):
    require(date.fromisoformat(as_of).isoformat() == as_of, "expected ISO date")
    return simulate(book / "hold_exit", as_of)


def record_closing(root, live, day):
    path = root / "closing" / (day + ".json")
    if path.exists():
        if load(path)["status"] == "observed":
            return
        path = root / "reconciled_closing" / (day + ".json")
        if path.exists():
            return
    try:
        result = closing(live, day)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        if path.parent.name == "reconciled_closing":
            return
        result = {
            "status": "gap",
            "day": day,
            "cases": [],
            "gaps": [{"reason": str(exc)}],
        }
    put(path, result)


def run(book, live, day, sessions, early, base_url, *, clock=now, sleep=time.sleep):
    root = book / "hold_exit"
    check_registration(root)
    require(
        date.fromisoformat(day).isoformat() == day
        and day >= START
        and clock().astimezone(CHINA).date().isoformat() == day
        and day in sessions,
        "natural market session required",
    )
    require(
        all(date.fromisoformat(d).isoformat() == d for d in sessions),
        "invalid market calendar",
    )
    relevant = sorted({d for d in sessions if START <= d <= day})
    put(root / "calendar" / (day + ".json"), {"day": day, "sessions": relevant})
    for previous in relevant:
        if previous < day or not early:
            record_closing(root, live, previous)
    if not early:
        return status(book, day)
    client = XiaocaoClient(
        base_url=base_url,
        cache=None,
        retries=0,
        timeout=3,
        minimum_request_interval=0.8,
    )
    for slot in WINDOWS:
        path = root / "quotes" / day / (slot + ".json")
        if path.exists():
            continue
        snapshot = status(book, day)
        codes = sorted(
            {
                c["code"]
                for c in snapshot["cases"]
                if c["date"] < day and not c["complete"]
            }
        )
        quotes, errors = {}, {}
        if codes:
            wait_until(at(day, slot), clock, sleep)
        for code in codes:
            try:
                require(
                    at(day, slot) <= clock() < at(day, slot) + timedelta(minutes=1),
                    "natural quote window missed",
                )
                quotes[code] = quote_at(client, code, day, slot, clock)
            except (
                ApiError,
                ValueError,
                TypeError,
                KeyError,
                OSError,
                RuntimeError,
            ) as exc:
                errors[code] = str(exc)
        put(path, {"day": day, "slot": slot, "quotes": quotes, "errors": errors})
    return status(book, day)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    default = root / "output/research/entry_clock_forward"
    p = argparse.ArgumentParser(description=__doc__)
    cmd = p.add_mutually_exclusive_group(required=True)
    cmd.add_argument("--init", action="store_true")
    cmd.add_argument("--as-of", metavar="YYYY-MM-DD")
    args = p.parse_args()
    if args.init:
        result = register(default, root / "output/live", now())
    else:
        result = status(default, args.as_of)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
