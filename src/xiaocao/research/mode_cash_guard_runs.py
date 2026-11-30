"""Publish the two fixed-decision research_run receipts together without writing a verdict ledger."""
import datetime as dt
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

COSTS = ("normal", "stress")
ARTIFACTS = ("manifest.json", "trades.jsonl", "verdict.json")


def _market_today():
    return dt.datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def registration_digest(registration):
    return _sha(_bytes(registration))


def source_digest(registration, report, rows_by_cost):
    """Bind the single decision to its registration, source bytes, original frozen signals and exact cohort."""
    signals = {key: [lot.get("terminal_receipt_sha256"), lot.get("snapshot_raw_sha256")]
               for key, lot in report["lots"].items()}
    return _sha(_bytes({"registration": registration_digest(registration), "as_of": report["as_of"],
                        "sources": report["source_sha256"], "signals": signals, "rows": rows_by_cost}))


def _require(value, message):
    if not value:
        raise ValueError(message)


def _read_pair(root, folder, expected):
    target = root / folder
    pair_raw = (target / "pair.json").read_bytes()
    pair = json.loads(pair_raw)
    for field, value in expected.items():
        _require(pair.get(field) == value, f"mode cash fixed run identity changed: {field}")
    files = {f"{cost}/{name}" for cost in COSTS for name in ARTIFACTS}
    _require(files == set(pair["files"]), "incomplete mode cash fixed run pair")
    result = {str(folder / "pair.json"): pair_raw}
    for filename in sorted(files):
        raw = (target / filename).read_bytes()
        _require(_sha(raw) == pair["files"][filename], "mode cash fixed run digest mismatch: " + filename)
        result[str(folder / filename)] = raw
    return result


def _write_one(root, stage, folder, cost, registration, rows):
    rel = folder / cost
    target = stage / rel
    target.mkdir(parents=True)
    trades = rel / "trades.jsonl"
    (stage / trades).write_bytes(b"".join(_bytes(row) + b"\n" for row in rows))
    result = subprocess.run([
        sys.executable, str((root / "scripts/research_run.py").resolve()), "--trades", str(trades),
        "--run-dir", str(rel), "--run-id", folder.name + "-" + cost, "--id", registration["hypothesis_id"],
        "--protocol-id", registration["protocol_id"], "--claim", registration["thesis"],
        "--method", "Registered forward original-ticket paired returns, " + cost + " transaction costs",
        "--n-tried", str(registration["n_tried"]), "--min-days", str(registration["min_days"]),
        "--alpha", str(registration["alpha"]),
    ], cwd=stage, capture_output=True, text=True, timeout=60)
    _require(result.returncode == 0, f"mode cash formal {cost} guard failed: {result.stderr[-500:]}")
    manifest = json.loads((target / "manifest.json").read_bytes())
    verdict = json.loads((target / "verdict.json").read_bytes())
    _require(manifest["inputs"]["trades_sha256"] == _sha((stage / trades).read_bytes())
             and manifest["inputs"]["n_rows"] == len(rows)
             and manifest["artifacts"]["trades"] == str(trades) and manifest["ledger_entry"] is None
             and manifest["verdict"]["status"] == verdict["verdict"] in {"PASS", "REJECTED"},
             "mode cash formal guard returned inconsistent artifacts")


def prepare(root: Path, as_of: dt.date, report: dict, registration: dict) -> dict[str, bytes]:
    """Original weekly plan writer only. A fixed failure or sparse cohort cannot be retried on a later sample."""
    if as_of.isoformat() != registration.get("decision_date") or report.get("status") != "observed":
        return {}
    from xiaocao.research.weekly_insights import guard_rows

    try:
        _require(report["as_of"] == as_of.isoformat(), "mode cash report cutoff differs from fixed decision")
        registered = dt.datetime.fromisoformat(registration["registered_at"])
        _require(registered.utcoffset() == dt.timedelta(hours=8) and
                 registered.date() < dt.date.fromisoformat(registration["oos_split"]) <= as_of
                 and registration["hypothesis_id"] == "mode-cash-forward"
                 and registration["protocol_id"] == "shortline-book-b-v1" and registration["n_tried"] == 3
                 and registration["alpha"] == .05 and registration["min_days"] == 8, "invalid fixed mode cash registration")
        registered_day = registered.date().isoformat()
        by_cost = {c: guard_rows(report, registered_day, c) for c in COSTS}
        if not any(by_cost.values()):
            return {}
        order = [[r["lot_id"] for r in by_cost[c]] for c in COSTS]
        _require(order[0] == order[1] and len(set(order[0])) == len(order[0]), "unpaired formal cost cases")
        for cost, rows in by_cost.items():
            _require(all(registered_day < r["day"] <= as_of.isoformat() and r["cost_case"] == cost
                         and r["selection_timing"] == "pre_entry" for r in rows), "invalid formal run input dates or costs")
        identity = {"schema_version": 1, "decision_date": as_of.isoformat(), "registered_day": registered_day,
                    "registration_sha256": registration_digest(registration),
                    "source_sha256": source_digest(registration, report, by_cost)}
        study = "mode-cash-forward-" + as_of.isoformat()
        folder = Path("output/research/runs") / study
        research = root / "output/research"
        if not (root / folder).exists() and _market_today() != as_of:
            raise ValueError("no published pair from original Shanghai decision date")
        research.mkdir(parents=True, exist_ok=True)
        with (research / ("." + study + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not (root / folder).exists():
                (root / folder).parent.mkdir(exist_ok=True)
                # The harness records relative canonical artifact paths. Only the cwd is staged.
                with tempfile.TemporaryDirectory(prefix=".mode-cash-stage-", dir=research) as temporary:
                    stage = Path(temporary)
                    for cost in COSTS:
                        _write_one(root, stage, folder, cost, registration, by_cost[cost])
                    pair = stage / folder
                    files = {f"{cost}/{n}": _sha((pair / cost / n).read_bytes()) for cost in COSTS for n in ARTIFACTS}
                    (pair / "pair.json").write_bytes(_bytes({**identity, "files": files}) + b"\n")
                    _read_pair(stage, folder, identity)
                    os.rename(pair, root / folder)
            return _read_pair(root, folder, identity)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, subprocess.SubprocessError) as exc:
        raise ValueError(f"mode cash fixed guard evidence gap: {exc}") from exc
