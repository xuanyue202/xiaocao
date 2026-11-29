"""Observe formerly multi-board stocks in original morning sources, without fetching prices."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time
import hashlib
import json
import math
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from xiaocao.live.morning_bundle import _checkpoint
from xiaocao.utils.atomic_files import atomic_write

ROOT = Path(__file__).resolve().parents[1]
CHINA = ZoneInfo("Asia/Shanghai")
FORWARD = "2026-11-30"
HISTORY = "2026-10-20"
PROTOCOL = "original-morning-broken-high-panel-v1"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def market_time(value, day):
    ts = datetime.fromisoformat(value)
    require(ts.tzinfo is not None, "missing source timezone")
    ts = ts.astimezone(CHINA)
    require(ts.date().isoformat() == day, "source belongs to another day")
    return ts


def panel(live, day):
    """Narrow stock-index batches observed in that actual producer's opening run."""
    sources = []
    try:
        checkpoint, checkpoint_hash = _checkpoint(live, day)
        capture = checkpoint["capture"]
        cutoff = market_time(capture["captured_at"], day)
        require(cutoff.time() < time(9, 30), "producer capture reached the 09:30 opening")
        readiness = capture["source_readiness"]
        require(readiness["trade_date"] == day, "supplier request date mismatch")
        receipts = [r for r in readiness["sources"] if r["source"] == "stock_index"]
        require(receipts, "no original stock-index batches")
        rows, conflicts = {}, set()
        for r in receipts:
            start, end = (market_time(r[k], day) for k in ("observed_at", "completed_at"))
            require(start <= end <= cutoff and time(9, 25) <= start.time(), "stock-index read outside opening window")
            require(r["status"] == "populated" and r["requested_date"] == day and not r["missing_codes"],
                    "stock-index batch incomplete")
            digest = r["response_sha256"]
            path = live / "morning_sources" / "normalized" / (digest + ".json")
            require(path.resolve() == Path(r["response_path"]).resolve() and path.parent == live / "morning_sources/normalized",
                    "unbound stock-index path")
            raw = path.read_bytes()
            require(hashlib.sha256(raw).hexdigest() == digest, "stock-index digest mismatch")
            batch = json.loads(raw)
            requested = set(r["requested_codes"])
            require(len(batch) == len(requested) == r["row_count"] and {v["code"] for v in batch} == requested,
                    "stock-index membership mismatch")
            sources.append({"sha256": digest, "observed_at": start.isoformat(), "completed_at": end.isoformat(), "rows": len(batch)})
            for item in batch:
                code = item["code"]
                require(isinstance(code, str) and code, "invalid stock-index code")
                if not code.endswith((".XSHG", ".XSHE")) or code.startswith(("688", "689")):
                    continue
                name, st = item.get("codeName"), item.get("isPreSt")
                height, opening = item.get("ylimitupdays"), item.get("openPctChangeRate")
                parts = str(item.get("tradeTimestamp") or "").split(":")
                if len(parts) != 4 or not all(v.isdigit() for v in parts) or len(parts[3]) != 3:
                    conflicts.add(code)
                    continue
                quote = time(*map(int, parts[:3]), int(parts[3]) * 1000)
                if (not isinstance(name, str) or not name or type(st) is not int or st != 0 or "ST" in name.upper()
                        or not time(9, 25) <= quote <= end.time() or type(height) is not int or height < 0):
                    conflicts.add(code)
                    continue
                trade = item.get("trade")
                price_present = type(trade) in (int, float) and math.isfinite(trade) and trade > 0
                opened = opening if price_present and type(opening) in (int, float) and math.isfinite(opening) else None
                row = {"code": code, "name": name, "prior_boards": height, "opening_pct": opened}
                if code in rows and rows[code] != row:
                    conflicts.add(code)
                rows[code] = row
        for code in conflicts:
            rows.pop(code, None)
        return {"date": day, "status": "observed", "checkpoint_sha256": checkpoint_hash, "sources": sources, "producer_captured_at": cutoff.isoformat(),
                "covered_codes": len(rows), "excluded_or_conflicting_rows": sorted(conflicts), "rows": rows}
    except (ValueError, KeyError, OSError, TypeError, AttributeError) as exc:
        return {"date": day, "status": "gap", "reason": str(exc), "sources": sources}


def compare(prior, today):
    record = {"day": today["date"], "previous_session": prior["date"]}
    if prior["status"] != "observed" or today["status"] != "observed":
        return {**record, "status": "source_gap"}
    previous_high = sorted(k for k, r in prior["rows"].items() if r["prior_boards"] >= 2)
    broken, missing, continuing = [], [], []
    for code in previous_high:
        row = today["rows"].get(code)
        if row is None:
            missing.append(code)
        elif row["prior_boards"] == 0:
            broken.append(row)
        elif row["prior_boards"] == prior["rows"][code]["prior_boards"] + 1:
            continuing.append(row)
        else:
            missing.append(code)
    low = [v for _, v in sorted(today["rows"].items()) if v["prior_boards"] == 1]

    def group(rows):
        openings = [r["opening_pct"] for r in rows if r["opening_pct"] is not None]
        return {"members": rows, "count": len(rows), "priced": len(openings),
                "observed_median_opening_pct": median(openings) if openings else None}

    groups = {"broken_proxy": group(broken), "first_board": group(low)}
    usable = bool(broken and low and not missing and
                  all(g["priced"] == len(g["members"]) for g in groups.values()))
    return {**record, "status": "observed", "previously_multi_board": previous_high, "lost_or_inconsistent": missing,
            "still_multi_board": group(continuing), **groups, "complete_pair_within_observed_panels": usable}


def build(live, as_of):
    start = HISTORY if as_of < FORWARD else FORWARD
    result = {"protocol": PROTOCOL, "family": "historical" if start == HISTORY else "natural", "as_of": as_of,
              "start": start, "authority": 0, "calendar_gap": None, "sources": {}, "comparisons": [],
              "population": "Original morning stock_index batches. Missing or out-of-pool stocks remain unknown.",
              "interpretation": "Yesterday board count returning to zero in the supplier snapshot is a proxy. "
                                "Suspension, traded volume and exchange closing flags are not independently verified. Each original "
                                "source and the capture must precede 09:30. A 09:26 decision may precede these sources."}
    require(start <= as_of, "date before study")
    try:
        calendar = json.loads((live / "book_t_v2_trading_calendar.json").read_bytes())
        days = calendar["open_dates"]
        require(calendar["source"] == "p-xcapi" and days and days == sorted(set(days)) and days[-1] == calendar["as_of"]
                and all(date.fromisoformat(d).isoformat() == d for d in days), "invalid published SSE calendar")
        require(days[0] < start, "calendar missing prior session")
    except (ValueError, KeyError, OSError, TypeError) as exc:
        result["calendar_gap"] = {"reason": str(exc), "requested_through": as_of}
        return result
    if days[-1] < as_of:
        result["calendar_gap"] = {"last_published_session": days[-1], "requested_through": as_of}
    sessions = [d for d in days if start <= d <= as_of]
    previous = max(d for d in days if d < start)
    sequence = [previous, *sessions]
    result["calendar"] = {"source": "p-xcapi", "sessions": sequence,
                          "dates_sha256": hashlib.sha256("\n".join(sequence).encode()).hexdigest()}
    observations = [panel(live, day) for day in sequence]
    result["sources"] = {p["date"]: {k: v for k, v in p.items() if k != "rows"} for p in observations}
    result["comparisons"] = [compare(a, b) for a, b in zip(observations, observations[1:])]
    return result


def preserve_natural_prefix(result, folder):
    """Continue the last published natural panel on exactly its exchange sessions."""
    if result["family"] != "natural":
        return result
    paths = sorted(p for p in folder.glob("*.json") if FORWARD <= p.stem < result["as_of"])
    for path in reversed(paths):
        raw = path.read_bytes()
        prior = json.loads(raw)
        require((prior["as_of"], prior["family"], prior["protocol"]) == (path.stem, "natural", PROTOCOL),
                "invalid prior panel receipt")
        if prior.get("calendar"):
            break
    else:
        return result
    locked = prior["calendar"]["sessions"]
    require(locked and locked == sorted(set(locked)) and locked[-1] <= path.stem
            and prior["calendar"]["dates_sha256"] == hashlib.sha256("\n".join(locked).encode()).hexdigest()
            and set(prior["sources"]) == set(locked)
            and [(r["previous_session"], r["day"]) for r in prior["comparisons"]] == list(zip(locked, locked[1:])),
            "prior panel calendar and result disagree")
    result["previous_receipt"] = {"as_of": path.stem, "sha256": hashlib.sha256(raw).hexdigest()}
    if result.get("calendar", {}).get("sessions", [])[:len(locked)] != locked:
        result["calendar_gap"] = {"reason": "current calendar conflicts with published natural prefix",
                                  "last_verified_session": locked[-1], "requested_through": result["as_of"],
                                  "current_calendar": result.get("calendar"), "source_gap": result["calendar_gap"]}
        for key in ("calendar", "sources", "comparisons"):
            result[key] = prior[key]
        return result
    changed = [d for d in locked if prior["sources"][d] != result["sources"][d]]
    result["prior_source_conflicts"] = changed
    result["sources"].update(prior["sources"])
    n = len(prior["comparisons"])
    result["comparisons"][:n] = prior["comparisons"]
    if locked[-1] in changed and len(result["comparisons"]) > n:
        first = result["comparisons"][n]
        result["comparisons"][n] = {"day": first["day"], "previous_session": locked[-1], "status": "source_gap",
                                    "reason": "previous session source differs from the published original"}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    cutoff = parser.parse_args().as_of
    require(cutoff <= datetime.now(CHINA).date(), "future study cutoff")
    report = build(ROOT / "output/live", cutoff.isoformat())
    folder = ROOT / "output/research/broken_high_panel" / report["family"]
    report = preserve_natural_prefix(report, folder)
    dest = folder / (cutoff.isoformat() + ".json")
    raw = (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    atomic_write(dest, raw, immutable=True)
    print(json.dumps({"path": str(dest), "family": report["family"], "calendar_gap": report["calendar_gap"],
                      "sessions": len(report["comparisons"]),
                      "complete_pairs": sum(v.get("complete_pair_within_observed_panels", False)
                                            for v in report["comparisons"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
