"""Settle frozen historical pause hypotheses in separate, research-only accounts."""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
from datetime import date
from pathlib import Path

import research_pause_opportunities as pause
from research_forward_quotes import CHINA, now

from xiaocao.api.errors import XiaocaoError
from xiaocao.utils.atomic_files import atomic_write

SOURCE = Path("output/research/pause_and_hold_20261129/history/results.json")
SOURCE_SHA256 = "2ad4e950637e37e52fee7283198ff00baea465d373272db5bbba6c564659e428"
ANCHOR = "2026-11-27"
VERSION = "historical-pause-carry-v1"


def folder(root):
    return Path(root) / "output/research/pause_opportunities_carry"


def _accounts(raw):
    pause.require(hashlib.sha256(raw).hexdigest() == SOURCE_SHA256, "historical research anchor changed")
    source = json.loads(raw)
    initial = pause.cents(source["cash_control"]["capital"])
    cases = [
        ("remove_pause_only", "2026-11-26", source["remove_performance_gate_only"][
            "2026-11-26_with_participation_and_rollover"]),
        *((case, "2026-11-20", data["participation_limited_until_exit"])
          for case, data in source["distinct_research_case_allow_fresh_recheck_and_marketable_retry"].items()),
    ]
    arms = {}
    for case, day, rows in cases:
        [code] = source["originals"][day]["selected_before_fill"]
        for scenario in pause.COSTS:
            row = rows[scenario]
            remaining = row["unsold"]
            if not remaining:
                continue
            cash = pause.cents(row["final_cash"])
            realized = pause.cents(row["realized_increment_vs_cash"])
            remaining_basis = initial + realized - cash
            bought = row["buy_quantity"]
            purchase = pause.cents(row["cash_out"])
            pause.require(
                row["asof"] == ANCHOR and 0 < remaining <= bought
                and remaining + sum(s["shares"] for s in row["sales"]) == bought
                and abs(remaining_basis * bought - purchase * remaining) <= bought,
                "invalid historical remaining cost or volume",
            )
            arms[f"{case}/{scenario}"] = {
                "initial": initial, "cash": cash, "realized": realized,
                "fees": pause.cents(row["buy_fee"]) + pause.cents(row["sell_fees_paid"]),
                "lots": [{"code": code, "entry": day, "basis": remaining_basis, "shares": remaining}],
            }
    return arms


def _registered(root):
    base = folder(root)
    reg = pause.read(base / "registration.json")
    raw = (base / "anchors" / (SOURCE_SHA256 + ".json")).read_bytes()
    pause.require(
        reg["source_sha256"] == SOURCE_SHA256 and reg["version"] == VERSION
        and reg["costs"] == pause.COSTS and reg["accounts"] == _accounts(raw),
        "historical carry registration mismatch",
    )
    return reg


def register(root, stamp):
    base = folder(root)
    if (base / "registration.json").is_file():
        return _registered(root)
    pause.require(
        stamp.tzinfo is not None and ANCHOR < stamp.astimezone(CHINA).date().isoformat() < pause.FIRST,
        "historical carry must be registered before its first session",
    )
    raw = (Path(root) / SOURCE).read_bytes()
    accounts = _accounts(raw)
    atomic_write(base / "anchors" / (SOURCE_SHA256 + ".json"), raw, immutable=True)
    return pause.freeze(base / "registration.json", {
        "registered_at": stamp.isoformat(), "source_sha256": SOURCE_SHA256,
        "source_path": SOURCE.as_posix(), "version": VERSION, "asof": ANCHOR,
        "authority": 0, "costs": pause.COSTS, "accounts": accounts,
    })


def _journal(root):
    reg = _registered(root)
    previous = reg["sha256"]
    days = []
    for path in sorted((folder(root) / "days").glob("*.json")):
        record = pause.read(path)
        pause.require(record["day"] == path.stem and record["previous"] == previous
                      and record["registration_sha256"] == reg["sha256"], "historical carry chain mismatch")
        days.append(record)
        previous = record["sha256"]
    return reg, days


def _quotes(root, day, codes, client):
    quotes, sources, failures = {}, {}, {}
    shared = pause.folder(root) / "days" / (day + ".json")
    existing = {}
    if codes and shared.exists():
        rec = pause.read(shared)
        pause.require(rec["day"] == day, "shared quote date mismatch")
        existing = rec["quotes"]
        # The natural observer already tried these codes. Preserve its missing-quote
        # evidence and avoid a second request with a potentially different result.
        for code in codes & rec.get("quote_errors", {}).keys():
            failures[code] = f"{code}: {rec['quote_errors'][code]}"
    for code in sorted(codes - failures.keys()):
        if code in existing:
            quotes[code], sources[code] = existing[code], str(rec["sha256"])
            continue
        try:
            quotes[code] = pause.closing_quote(client, code, day)
            sources[code] = "current_post_close_minute_and_status"
        except (XiaocaoError, OSError, ValueError, KeyError, ArithmeticError, TypeError) as exc:
            failures[code] = f"{code}: {exc}"
    return quotes, sources, failures


def observe(root, day, sessions, client, *, clock=now):
    stamp = clock()
    pause.require(stamp.tzinfo is not None, "aware observation time required")
    stamp = stamp.astimezone(CHINA)
    ds = sorted({str(d) for d in sessions})
    pause.require(stamp.date().isoformat() == day and stamp.hour >= 15 and day >= pause.FIRST
                  and day in ds and all(date.fromisoformat(d).isoformat() == d and d <= day for d in ds),
                  "current certified post-close session required")
    base = folder(root)
    with (base / "observer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reg, days = _journal(root)
        prior = days[-1] if days else reg
        anchor = prior.get("day", ANCHOR)
        if day == anchor:
            return prior
        pause.require(ds[0] <= anchor < day, "calendar coverage or observation order invalid")
        missed = [d for d in ds if anchor < d < day and d >= pause.FIRST]
        accounts = copy.deepcopy(prior["accounts"])
        codes = {lot["code"] for account in accounts.values() for lot in account["lots"]}
        quotes, sources, failures = _quotes(root, day, codes, client)
        gaps = (["missed_session:" + d for d in missed] if codes else []) + list(failures.values())
        trades, marks = {}, {}
        uncertain = dict(prior.get("uncertain_since", {}))
        for arm, account in accounts.items():
            lots = account["lots"]
            if lots and (missed or any(lot["code"] in failures for lot in lots)):
                uncertain.setdefault(arm, missed[0] if missed else day)
            scenario = arm.rsplit("/", 1)[1]
            trades[arm], marks[arm] = pause.transact(account, {"orders": []}, day, quotes, pause.COSTS[scenario])
        return pause.freeze(base / "days" / (day + ".json"), {
            "day": day, "observed_at": stamp.isoformat(), "authority": 0,
            "registration_sha256": reg["sha256"], "previous": prior["sha256"],
            "accounts": accounts, "trades": trades, "quotes": quotes, "quote_sources": sources,
            "gaps": gaps, "uncertain_since": uncertain, "net_liquidation_marks": marks,
        })


def status(root):
    reg, days = _journal(root)
    last = days[-1] if days else reg
    uncertain = last.get("uncertain_since", {})
    arms = {}
    for arm, account in last["accounts"].items():
        open_qty = sum(lot["shares"] for lot in account["lots"])
        settled = account["cash"] - account["initial"] if not open_qty else None
        arms[arm] = {
            "remaining_shares": open_qty, "realized_cents": account["realized"],
            "net_vs_cash_cents": settled if arm not in uncertain else None,
            "conditional_net_vs_cash_cents": settled if arm in uncertain else None,
            "state": "open" if open_qty else ("conditional_closed" if arm in uncertain else "closed"),
            "uncertain_since": uncertain.get(arm),
        }
    return {"registration_sha256": reg["sha256"], "source_sha256": SOURCE_SHA256, "authority": 0,
            "through": last.get("day", ANCHOR), "sessions": len(days), "arms": arms,
            "coverage_gaps": {r["day"]: r["gaps"] for r in days if r["gaps"]}}
