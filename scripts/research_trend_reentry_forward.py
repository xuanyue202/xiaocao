"""Read dated Paper T v1 receipts to measure suppressing immediate same-name re-entry.

Example from the repo root:
    PYTHONPATH=src .venv/bin/python scripts/research_trend_reentry_forward.py --as-of 2026-11-29

The original funded book and the challenger both start at the registered closing
mark. This research reader writes only content-addressed reports and per-session
evidence bindings below output/research. An unresolved input exits with status 2.
"""

import argparse
import copy
import hashlib
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "output/research/cycle_principles_20261129/trend"
REGISTRATION = ROOT / "docs/research/2026-11-29-trend-reentry.json"
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
from research_paper_vs_market import dated_snapshot, observed_time

from xiaocao.kol.publication import canonical_sha256

LIVE = ROOT / "output/live"
ANCHOR = "2026-11-27"
RULE = "v1-own-trail-stop-two-subsequent-sessions-fixed-original-tickets"
SELL_REASONS = {"TREND_POSTURE_MISMATCH", "TREND_REBALANCE_R", "TREND_TRAIL_STOP"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def records(path):
    return [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]


def m(value):
    result = D(str(value))
    require(result.is_finite(), "invalid money")
    return result.quantize(D(".01"), rounding=ROUND_HALF_UP)


def charge(gross, side):
    return m(
        gross * D(".001")
        + max(D(5), gross * D(".0003"))
        + (gross * D(".0005") if side == "SELL" else 0)
    )


def known_record(record):
    require(
        record.get("book", "T") == "T"
        and not {
            "version",
            "schema",
            "schema_version",
            "account_version",
            "account_id",
            "book_version",
        }
        & set(record),
        "unreviewed version or account identity",
    )


def receipt(day):
    raw = (LIVE / f"book_t_v1_control_receipt_{day}.json").read_bytes()
    body = json.loads(raw)
    signed = body.pop("receipt_sha256")
    require(canonical_sha256(body) == signed, "control receipt hash")
    require(
        (body["consumer"], body["producer"], body["mode"], body["book"], body["as_of"])
        == (
            "book_t_v1_control",
            "kronos_screen/scripts/paper_record.py",
            "trend-only",
            "T",
            day,
        ),
        "unsupported control version",
    )
    require(
        not {"schema_version", "version", "schema"} & set(body),
        "unreviewed receipt version",
    )
    ident = body["writer_identity"]
    require(
        ident["automation_id"] == "xiaocao-daily-morning-execution"
        and ident["thread_id"]
        and ident["run_id"],
        "original morning writer identity",
    )
    sem = body["daily_semantics"]
    require(
        sem["book"] == "T"
        and sem["as_of"] == sem["selection"]["as_of"] == day
        and canonical_sha256(sem) == body["daily_semantics_sha256"],
        "daily semantic binding",
    )
    daily = set()
    for key, file in (
        ("positions", "positions.jsonl"),
        ("trades", "paper_trades.jsonl"),
        ("account", "paper_account_T.json"),
    ):
        require(
            body["artifact_paths"][key] == "output/live/" + file, "control source path"
        )
        digest = body["artifact_hashes"][key]
        p = ROOT / body["artifact_snapshots"][key]
        require(
            p.resolve()
            == (
                LIVE
                / "book_t_v1_control_artifacts"
                / day
                / (digest + Path(file).suffix)
            ).resolve()
            and not p.is_symlink(),
            "archived artifact path",
        )
        blob = p.read_bytes()
        require(sha(blob) == digest, "archived artifact digest")
        if key == "trades":
            morning = [json.loads(line) for line in blob.splitlines() if line.strip()]
            hashes = [
                canonical_sha256(r)
                for r in morning
                if r.get("book") == "T" and r.get("date") == day
            ]
            daily = set(hashes)
            require(len(daily) == len(hashes), "duplicates in morning")
        if key == "account":
            account = json.loads(blob)
            known_record(account)
            require(
                sha(str(account.get("created_at")).encode())
                == read(REGISTRATION)["anchor_account_creation_sha256"],
                "archived account identity changed",
            )
            require(
                account["initial_capital"] > 0
                and D(str(account["fee_rate"])) == D(".0001"),
                "unsupported capital/fee regime",
            )
    actions = [a for a in sem["actions"] if a["kind"] == "trade"]
    require(
        len(daily) == sem["trade_count"] == len(actions)
        and daily == {a["event_sha256"] for a in actions},
        "morning trades do not match receipt",
    )
    return sha(raw), daily, m(account["initial_capital"])


def closing(all_rows, day):
    rows = [r for r in all_rows if r.get("book") == "T" and r.get("date") == day]
    require(
        rows and all(all(h.get("book") == "T" for h in r["holdings"]) for r in rows),
        "missing marked T EOD holdings",
    )
    # The project's checker hardcodes B. Verify genuine T ownership before applying its
    # existing cent balances, identity, time, liquidation costs and close-mark checks.
    compatible = [
        {**r, "book": "B", "holdings": [{**h, "book": "B"} for h in r["holdings"]]}
        for r in rows
    ]
    checked = dated_snapshot(compatible, day)
    original = next(r for r in rows if r["ts"] == checked["ts"])
    require(
        original["initial_capital"] > 0 and not original.get("net_external_flows"),
        "changed funded account",
    )
    require(
        len({h["code"] for h in original["holdings"]}) == len(original["holdings"]),
        "multiple lots of same code require new rules",
    )
    known_record(original)
    gross_total = net_total = D(0)
    for holding in original["holdings"]:
        known_record(holding)
        require(
            type(holding["shares"]) is int and holding["shares"] > 0,
            "invalid original share count",
        )
        # Original writer stores the quote to 4 decimals; local equity close marks
        # have 2–3 and the archived series reconciles exactly at its cent precision.
        gross = m(holding["market_value"])
        require(
            gross == m(D(str(holding["latest_price"])) * holding["shares"]),
            "closing mark price times shares mismatch",
        )
        net = m(round(float(gross) * (1 - 0.0001), 2))
        require(
            m(holding["liquidation_value_after_fee"]) == net,
            "closing estimated liquidation fee mismatch",
        )
        gross_total += gross
        net_total += net
    require(
        gross_total == m(original["market_value"])
        and net_total == m(original["liquidation_value_after_fee"]),
        "closing holding aggregates mismatch",
    )
    return original


def key_positions(rows):
    return {r["code"]: r["shares"] for r in rows}


def cash_account(snap):
    return {
        "cash": m(snap["cash"]),
        "shares": key_positions(snap["holdings"]),
        "stops": {},
        "skips": [],
        "stress_extra": D(0),
        "stress_fundable": True,
    }


def step(arm, event, i, challenger):
    code, side, qty = event["code"], event["side"], event["shares"]
    gross, fee = m(event["gross_notional"]), m(event["fee"])
    require(
        type(qty) is int
        and qty > 0
        and gross > 0
        and fee >= 0
        and event.get("price", 0) > 0,
        "unsupported ticket quantity, gross or fee",
    )
    known_record(event)
    require(
        side in {"BUY", "SELL"} and fee == m(round(float(gross) * 0.0001, 2)),
        "ticket fee inconsistent with v1",
    )
    # The producer computes gross on the unrounded quote and publishes buy/sell
    # prices at three/four decimals. Only tolerate their half-tick times quantity.
    tick = D(".001") if side == "BUY" else D(".0001")
    require(
        abs(D(str(event["price"])) * qty - gross) <= tick * qty / 2 + D(".005"),
        "ticket price times shares mismatch",
    )
    if side == "BUY":
        # Once a sale has occurred, the rest of that session and the next two
        # exchange sessions are ineligible for repurchase of the same instrument.
        if challenger and i - arm["stops"].get(code, (-1000, None))[0] in (0, 1, 2):
            arm["skips"].append(
                {
                    "date": event["date"],
                    "stop_day": arm["stops"][code][1],
                    "code": code,
                    "shares": qty,
                    "event_sha256": canonical_sha256(event),
                }
            )
            return
        require(code not in arm["shares"], "top-up/new lot shape differs from protocol")
        arm["shares"][code] = qty
        arm["cash"] -= gross + fee
    elif side == "SELL":
        if challenger and code not in arm["shares"]:
            return
        require(
            arm["shares"].pop(code, None) == qty
            and event.get("reason") in SELL_REASONS,
            "unsupported exit/partial lot",
        )
        arm["cash"] += gross - fee
        if event["reason"] == "TREND_TRAIL_STOP":
            arm["stops"][code] = (i, event["date"])
    else:
        raise ValueError("unknown original instruction side")
    require(arm["cash"] >= 0, "original ticket no longer funded in paired path")
    arm["stress_extra"] += charge(gross, side) - fee
    arm["stress_fundable"] &= arm["cash"] >= arm["stress_extra"]
    if not challenger:
        require(
            m(event["cash_after"]) == arm["cash"],
            "control ticket cash differs from ledger",
        )


def value(arm, snap):
    quotes = {h["code"]: h for h in snap["holdings"]}
    eq = arm["cash"]
    stress = eq - arm["stress_extra"]
    for code, qty in arm["shares"].items():
        h = quotes.get(code)
        require(
            h and h["shares"] == qty,
            "missing closing mark or original quantity mismatch",
        )
        eq += m(h["liquidation_value_after_fee"])
        gross = m(h["market_value"])
        stress += gross - charge(gross, "SELL")
    return {
        "cash": float(arm["cash"]),
        "shares": dict(arm["shares"]),
        "net_equity": float(eq),
        "stress_equity": float(stress) if arm["stress_fundable"] else None,
        "stress_fundable": arm["stress_fundable"],
    }


def freeze(path, obj):
    payload = (
        json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        + "\n"
    ).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            require(
                path.read_bytes() == payload,
                "previously witnessed input or result changed: " + path.name,
            )


def verified_day(day, snap, day_events, positions):
    rec_sha, morning, capital = receipt(day)
    require(capital == m(snap["initial_capital"]), "morning/EOD capital mismatch")
    daily = {canonical_sha256(e) for e in day_events}
    require(
        len(day_events) == len(daily) and morning <= daily,
        "missing/duplicate original tickets",
    )
    previous = None
    close_ts = observed_time(snap["ts"])
    exits = []
    for e in day_events:
        ts = observed_time(e["ts"])
        require(
            ts.date().isoformat() == day
            and ts <= close_ts
            and (previous is None or ts >= previous),
            "ticket clock/sequence",
        )
        previous = ts
        stop = e["side"] == "SELL" and e.get("reason") == "TREND_TRAIL_STOP"
        require(canonical_sha256(e) in morning or stop, "unbound post-morning ticket")
        if stop:
            matches = [
                p
                for p in positions
                if p.get("book") == "T"
                and p.get("code") == e["code"]
                and p.get("exit_date") == day
                and p.get("status") == "closed"
                and p.get("exit_reason") == e["reason"]
                and p.get("shares") == e["shares"]
                and p.get("exit_price") == e["price"]
                and p.get("realized_pnl") == e.get("realized_pnl")
            ]
            require(
                len(matches) == 1, "missing or ambiguous dated natural stop closure"
            )
            exits.append(canonical_sha256(matches[0]))
    closed = [
        canonical_sha256(p)
        for p in positions
        if p.get("book") == "T"
        and p.get("exit_date") == day
        and p.get("status") == "closed"
        and p.get("exit_reason") == "TREND_TRAIL_STOP"
    ]
    require(
        sorted(exits) == sorted(closed) and len(set(exits)) == len(exits),
        "unmatched natural stop closure or sell ticket",
    )
    return {
        "date": day,
        "receipt_sha256": rec_sha,
        "eod_snapshot_sha256": canonical_sha256(snap),
        "ticket_digests": [canonical_sha256(e) for e in day_events],
        "natural_stop_lot_digests": exits,
    }


def centsdiff(a, b):
    return float(m(a) - m(b))


def phase_evidence(result):
    episodes = {
        (s["stop_day"], s["code"]): s["date"]
        for s in reversed(result.get("suppressed_tickets", []))
    }
    names = sorted({p[1] for p in episodes})
    daily = result["daily"]
    initial = result.get("initial", {})
    gate = {
        "distinct_stop_episodes": len(episodes),
        "symbols": names,
        "diagnostic_at": 10,
        "human_review_minimum": 20,
        "status": "observing",
        "eligible_for_human_review": False,
    }
    if not daily or not initial:
        return gate

    def dd(key):
        vals = [initial["stress_equity"]] + [r[key] for r in daily]
        if any(x is None for x in vals):
            return None
        peak = vals[0]
        worst = 0.0
        for val in vals:
            peak = max(peak, val)
            worst = max(worst, 1 - val / peak)
        return round(worst * 100, 5)

    gate["control_stress_drawdown_pct"] = dd("stress_control")
    gate["challenger_stress_drawdown_pct"] = dd("stress_challenger")
    if len(episodes) >= 10:
        gate["status"] = "diagnostic_only"
    if (
        result["gaps"]
        or len(episodes) < 20
        or len(names) < 3
        or result["stress_delta_yuan"] is None
    ):
        return gate
    # A sleeve can still carry the control's rejected holding beyond the tenth
    # signal. Split only at a common portfolio with no unresolved stop window.
    tenth = sorted(episodes.values())[9]
    boundary = next(
        (r for r in daily if r["day"] >= tenth and r["paired_episode_closed"]), None
    )
    if boundary is None or not daily[-1]["paired_episode_closed"]:
        gate["status"] = "observing_open_episode"
        return gate
    first_ten_cut = boundary["day"]
    first_period = sum(d <= first_ten_cut for d in episodes.values())
    second_period = len(episodes) - first_period
    first = next(r for r in daily if r["day"] == first_ten_cut)
    if first["stress_control"] is None or first["stress_challenger"] is None:
        return gate
    early = centsdiff(first["stress_challenger"], first["stress_control"])
    late = centsdiff(result["stress_delta_yuan"], early)
    gate["phase_cut"] = first_ten_cut
    gate["phase_episode_counts"] = [first_period, second_period]
    gate["phase_stress_diff_yuan"] = [early, late]
    gate["eligible_for_human_review"] = bool(
        second_period >= 10
        and min(early, late) > 0
        and gate["challenger_stress_drawdown_pct"]
        <= gate["control_stress_drawdown_pct"]
    )
    if gate["eligible_for_human_review"]:
        gate["status"] = "eligible_to_submit_for_human_review_only"
    return gate


def exchange_sessions(cutoff):
    """Merge locally witnessed official calendar prefixes if the latest source rolls."""
    current = read(LIVE / "book_t_v2_trading_calendar.json")
    original = current["open_dates"]
    require(
        current["source"] == "p-xcapi"
        and original
        and original == sorted(set(original))
        and all(date.fromisoformat(d).isoformat() == d for d in original)
        and original[-1] == current["as_of"],
        "invalid exchange calendar source",
    )
    latest = [d for d in original if ANCHOR <= d <= cutoff]
    fragment = None
    if latest:
        fragment = {
            "source": "p-xcapi",
            "from": max(ANCHOR, original[0]),
            "through": latest[-1],
            "open_dates": latest,
        }
    windows = []
    folder = HERE / "forward" / "calendars"
    for path in folder.glob("*.json"):
        saved = read(path)
        require(canonical_sha256(saved) == path.stem, "calendar archive integrity")
        if saved["from"] <= cutoff:
            windows.append(saved)
    if fragment is not None:
        windows.append(fragment)
    covered = {}
    for w in windows:
        opened = set(w["open_dates"])
        start = date.fromisoformat(w["from"])
        end = min(date.fromisoformat(w["through"]), date.fromisoformat(cutoff))
        for n in range((end - start).days + 1):
            d = (start + timedelta(days=n)).isoformat()
            require(
                d not in covered or covered[d] == (d in opened),
                "overlapping exchange calendars disagree",
            )
            covered[d] = d in opened
    require(covered.get(ANCHOR), "exchange calendar anchor unavailable")
    horizon = max(covered)
    a = date.fromisoformat(ANCHOR)
    for n in range((date.fromisoformat(horizon) - a).days + 1):
        d = a + timedelta(days=n)
        require(
            d.isoformat() in covered or d.weekday() >= 5,
            "gap between rolling exchange calendars",
        )
    return sorted(d for d, opened in covered.items() if opened), horizon, fragment


def main(asof, *, today=None):

    last = ANCHOR
    out = {
        "rule": RULE,
        "as_of": asof,
        "start": ANCHOR,
        "status": "no_forward_sessions",
        "daily": [],
        "gaps": [],
    }
    try:
        cutoff = date.fromisoformat(asof)
        require(
            cutoff.isoformat() == asof and cutoff >= date.fromisoformat(ANCHOR),
            "require YYYY-MM-DD at or after anchor",
        )
        require(
            cutoff <= (today or datetime.now(ZoneInfo("Asia/Shanghai")).date()),
            "requested future Shanghai date",
        )
        registration = read(REGISTRATION)
        require(
            registration["rule"] == RULE
            and registration["script_sha256"] == sha(Path(__file__).read_bytes()),
            "protocol version changed",
        )
        out["registration_sha256"] = canonical_sha256(registration)
        raw = [
            r
            for r in records(LIVE / "paper_holdings_T_snapshots.jsonl")
            if r.get("book") == "T" and ANCHOR <= r["date"] <= asof
        ]
        events = [
            e
            for e in records(LIVE / "paper_trades.jsonl")
            if e.get("book") == "T" and ANCHOR < e["date"] <= asof
        ]
        positions = [
            r
            for r in records(LIVE / "positions.jsonl")
            if r.get("book") == "T" and ANCHOR < str(r.get("exit_date") or "") <= asof
        ]
        ds, calendar_through, calendar_fragment = exchange_sessions(asof)
        anchor = closing(raw, ANCHOR)
        receipt_hash, _, capital = receipt(ANCHOR)
        require(capital == m(anchor["initial_capital"]), "anchor capital mismatch")
        require(
            receipt_hash == registration["anchor_receipt_sha256"]
            and canonical_sha256(anchor) == registration["anchor_snapshot_sha256"],
            "anchor changed",
        )
        require(
            not (LIVE / ".ledger_txn/pending.json").exists(),
            "unresolved paper ledger transaction",
        )
        base = cash_account(anchor)
        challenge = copy.deepcopy(base)
        initial = value(base, anchor)
        out.update(
            initial=initial,
            control=initial,
            challenger=initial,
            delta_yuan=0.0,
            stress_delta_yuan=0.0,
            natural_sessions=0,
            suppressed_tickets=[],
        )
        natural_days = (
            {r["date"] for r in raw}
            | {e["date"] for e in events}
            | {p["exit_date"] for p in positions}
        )
        for path in LIVE.glob("book_t_v1_control_receipt_????-??-??.json"):
            d = path.stem[-10:]
            if ANCHOR <= d <= asof:
                natural_days.add(d)
        missing = sorted(natural_days - set(ds))
        if missing:
            last = missing[0]
            raise ValueError(
                "original control, stop or dated T snapshot absent from exchange calendar"
            )
        previously_seen = {
            p.stem
            for p in (HERE / "forward" / "inputs").glob("*.json")
            if ANCHOR < p.stem <= asof
        }
        require(
            previously_seen <= set(ds),
            "a previously witnessed open session disappeared from calendar",
        )
        for i, day in enumerate(ds[ds.index(ANCHOR) + 1 :], 1):
            if day > asof:
                break
            last = day
            snap = closing(raw, day)
            require(
                snap["initial_capital"] == anchor["initial_capital"],
                "changed capital baseline",
            )
            day_events = [e for e in events if e["date"] == day]
            bound = verified_day(day, snap, day_events, positions)
            bound["session_index_from_anchor"] = i
            for e in day_events:
                step(base, e, i, False)
                step(challenge, e, i, True)
            b = value(base, snap)
            c = value(challenge, snap)
            require(
                base["shares"] == key_positions(snap["holdings"])
                and b["cash"] == snap["cash"]
                and b["net_equity"] == snap["total_equity_after_exit_fee"],
                "control does not reconcile to closing snapshot",
            )
            freeze(HERE / "forward" / "inputs" / (day + ".json"), bound)
            out["daily"].append(
                {
                    "day": day,
                    "input_sha256": canonical_sha256(bound),
                    "control_net": b["net_equity"],
                    "challenger_net": c["net_equity"],
                    "stress_control": b["stress_equity"],
                    "stress_challenger": c["stress_equity"],
                    "natural_tickets": len(day_events),
                    "paired_episode_closed": base["shares"] == challenge["shares"]
                    and all(
                        i - stop_index >= 2
                        for stop_index, _ in challenge["stops"].values()
                    ),
                }
            )
            sd = (
                centsdiff(c["stress_equity"], b["stress_equity"])
                if b["stress_fundable"] and c["stress_fundable"]
                else None
            )
            out.update(
                control=b,
                challenger=c,
                delta_yuan=centsdiff(c["net_equity"], b["net_equity"]),
                stress_delta_yuan=sd,
                natural_sessions=i,
                suppressed_tickets=list(challenge["skips"]),
                status="observed_to_last_verified_session",
            )
        require(
            all(e["date"] in ds for e in events),
            "original ticket on unproved exchange date",
        )
        first = max(
            date.fromisoformat(ANCHOR), date.fromisoformat(calendar_through)
        ) + timedelta(days=1)
        for n in range(max(0, (cutoff - first).days + 1)):
            day = first + timedelta(days=n)
            if day.weekday() < 5:
                last = day.isoformat()
                raise ValueError("calendar coverage ends before requested weekday")
        if calendar_fragment:
            freeze(
                HERE
                / "forward"
                / "calendars"
                / (canonical_sha256(calendar_fragment) + ".json"),
                calendar_fragment,
            )
    except (ValueError, TypeError, OSError, KeyError, ArithmeticError) as exc:
        out["gaps"].append({"day": last, "reason": str(exc)})
        out.update(status="unresolved", delta_yuan=None, stress_delta_yuan=None)
    out["review_gate"] = phase_evidence(out)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", required=True)
    args = parser.parse_args()
    try:
        require(
            date.fromisoformat(args.as_of).isoformat() == args.as_of,
            "expected YYYY-MM-DD",
        )
    except ValueError as exc:
        parser.error(str(exc))
    result = main(args.as_of)
    digest = canonical_sha256(result)
    file = HERE / "forward" / f"{args.as_of}-{digest}.json"
    freeze(file, result)
    print(
        json.dumps(
            {
                "report": str(file.relative_to(ROOT)),
                "status": result["status"],
                "natural_sessions": result.get("natural_sessions", 0),
                "delta_yuan": result.get("delta_yuan"),
                "gaps": result["gaps"],
            },
            ensure_ascii=False,
        )
    )
    sys.exit(2 if result["gaps"] else 0)
