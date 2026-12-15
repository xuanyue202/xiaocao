#!/usr/bin/env python3
"""Seal the corrected seven-session replay as formal and sensitivity A/B/C inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from xiaocao.research.kol_risk_shadow import (
    canonical, evidence_ref, validated_owned_trade_entries, write_once,
)


ROOT = Path(__file__).resolve().parents[1]
EXEC = ROOT / "output/live/book_b_live_execution"
CASES = (
    ("2026-10-14", "request", "B_earliest", "002531.XSHE"),
    ("2026-12-04", "request", "B_early", "300659.XSHE"),
)
BASELINE_LOTS = (
    ("2026-10-14", "002531.XSHE"),
    ("2026-10-21", "301052.XSHE"),
    ("2026-10-21", "002889.XSHE"),
    ("2026-12-04", "002165.XSHE"),
    ("2026-12-04", "300659.XSHE"),
)
PROFIT_COUNTEREXAMPLE = ("2026-11-26", "300753.XSHE")


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _initial_nav(day: str) -> tuple[str, dict, dict]:
    run_path = EXEC / "runs" / f"{day}.json"
    run = _read(run_path)
    if run.get("trade_date") != day:
        raise ValueError("HISTORICAL_RUN_DATE_INVALID")
    request_path = Path(run["review_rendezvous"]["request_path"])
    request = _read(request_path)
    unsigned = {key: value for key, value in request.items()
                if key not in {"request_id", "request_sha256"}}
    identifier = hashlib.sha256(canonical(unsigned)).hexdigest()
    if (request.get("request_id") != identifier or request.get("request_sha256") != identifier
            or request_path.name != f"{identifier}.request.json"):
        raise ValueError("HISTORICAL_INITIAL_REQUEST_INVALID")
    nav = Decimal(str(request["account_facts"]["settled_nav"]))
    if not nav.is_finite() or nav <= 0:
        raise ValueError("HISTORICAL_INITIAL_NAV_INVALID")
    return str(nav), evidence_ref(request_path), evidence_ref(run_path)


def _lot(entries: list[dict], journal_head: str, day: str, code: str) -> dict:
    lot_id = f"book-b:{day}:{code}:BUY"
    rows = [row for row in entries if row.get("lot_id") == lot_id]
    buys = [row for row in rows if row.get("kind") == "BUY"]
    sells = [row for row in rows if row.get("kind") == "SELL"]
    if not buys or not sells:
        raise ValueError(f"CLOSED_LOT_REQUIRED:{lot_id}")
    buy_shares = sum(row["shares"] for row in buys)
    sell_shares = sum(row["shares"] for row in sells)
    fee_bases = {row.get("fee_basis") for row in buys + sells}
    intent_hashes = {row.get("intent_sha256") for row in buys}
    if buy_shares != sell_shares or len(fee_bases) != 1 or len(intent_hashes) != 1:
        raise ValueError(f"CLOSED_LOT_INCONSISTENT:{lot_id}")

    def aggregate(parts: list[dict]) -> tuple[str, str, int, list[str]]:
        shares = sum(row["shares"] for row in parts)
        notionals = [Decimal(str(row["source"]["fill_notional"])) for row in parts]
        if any(value <= 0 for value in notionals):
            raise ValueError(f"CLOSED_LOT_NOTIONAL_INVALID:{lot_id}")
        total = sum(notionals, Decimal(0))
        return (str(total / Decimal(shares)),
                str(Decimal(sum(row["fee_cents"] for row in parts)) / 100),
                shares, [row["entry_hash"] for row in parts])

    entry_price, buy_fee, shares, buy_hashes = aggregate(buys)
    exit_price, sell_fee, _, sell_hashes = aggregate(sells)
    by_exit_day: dict[str, dict] = {}
    for row in sells:
        day_value = row["source"]["trade_date"]
        bucket = by_exit_day.setdefault(day_value, {"exit_day": day_value, "shares": 0,
                                                    "exit_notional_cny": Decimal(0),
                                                    "sell_fee_cny": Decimal(0)})
        bucket["shares"] += row["shares"]
        bucket["exit_notional_cny"] += Decimal(str(row["source"]["fill_notional"]))
        bucket["sell_fee_cny"] += Decimal(row["fee_cents"]) / 100
    realized_slices = [{**value, "exit_notional_cny": str(value["exit_notional_cny"]),
                        "sell_fee_cny": str(value["sell_fee_cny"])}
                       for _, value in sorted(by_exit_day.items())]
    planned = None
    for path in (EXEC / "plan_intents").glob("*.json"):
        value = _read(path)
        if (value.get("plan_id") == lot_id
                and value.get("plan_hash") == next(iter(intent_hashes))):
            planned = (value.get("plan") or {}).get("shares")
            break
    if isinstance(planned, bool) or not isinstance(planned, int) or planned < shares:
        raise ValueError(f"CLOSED_LOT_PLAN_INVALID:{lot_id}")
    return {
        "lot_id": lot_id, "rows": rows, "day": day,
        "exit_day": max(row["source"]["trade_date"] for row in sells),
        "code": code, "shares": shares, "planned_shares": planned, "entry_price": entry_price,
        "exit_price": exit_price, "buy_fee_cny": buy_fee, "sell_fee_cny": sell_fee,
        "fee_basis": next(iter(fee_bases)), "buy_entry_hashes": buy_hashes,
        "sell_entry_hashes": sell_hashes, "realized_slices": realized_slices,
        "journal_head_sha256": journal_head,
    }


def _signal(result: dict, base: Path, day: str, node: str, scenario: str,
            code: str) -> dict:
    node_value = result["node_results"][day][node]
    binding = node_value["cases"][scenario]["input_binding"]
    case_dir = base / binding["binding"]
    timing = node_value["timing_evidence"][scenario]
    if not timing:
        raise ValueError("PREFIX_TIMING_REQUIRED")
    available = max(item["observable_at"] for item in timing)
    expires = min(item["expires_at"] for item in timing)
    posterior = result["posterior_never_sent_to_model"][day]
    review = posterior["official_review"]
    run_path = EXEC / "runs" / f"{day}.json"
    run = _read(run_path)
    rendezvous = run.get("review_rendezvous") or {}
    if (run.get("trade_date") != day or rendezvous.get("completed_at") != review.get("completed_at")
            or rendezvous.get("requested_at") != review.get("requested_at")):
        raise ValueError("HISTORICAL_REVIEW_BINDING_INVALID")
    cutoffs = [review.get("completed_at"), review.get("review_wait_until"),
               rendezvous.get("completed_at"), rendezvous.get("review_wait_until")]
    for row in run.get("submission_observations") or []:
        cutoffs.extend(row.get(key) for key in (
            "claimed_at", "submitted_at", "counter_acceptance_proven_at"))
    cutoffs.extend((posterior.get("counter_acceptance_by_plan") or {}).values())
    cutoffs.extend(row.get("ts") for row in posterior.get("ownership_rows_for_same_plan_day") or [])
    cutoff = min(datetime.fromisoformat(value.replace("Z", "+00:00"))
                 for value in cutoffs if value).isoformat()
    refs = [evidence_ref(case_dir / name) for name in
            ("input.json", "reply.json", "model-receipt.json", "model-events.jsonl")]
    refs.append(evidence_ref(run_path))
    deltas = node_value["comparison"][scenario]["shadow_skip_deltas"]
    matches = [item for item in deltas if item.get("code") == code
               and item.get("A") == "keep" and item.get("B") == "skip"
               and item.get("assessment") == "source_informed_proposal_within_review_window_no_published_policy"]
    if len(matches) != 1:
        raise ValueError("REVIEWED_MODEL_SKIP_DELTA_REQUIRED")
    return {
        "status": "admitted", "decision": "veto_new_buy", "scope": "code",
        "applicable_codes": [code], "before_submit": True,
        "available_at": available, "review_cutoff": cutoff, "expires_at": expires,
        "time_evidence_mode": "historical_counterfactual", "evidence_refs": refs,
        "gaps": ["historical_counterfactual_model_latency_not_committed",
                 "cn_source_clock_not_independently_replayed_on_remote_mac"],
    }


def _event(capsule: Path, lot: dict, signal: dict) -> dict:
    return {
        "event_id": lot["lot_id"], "day": lot["day"], "exit_day": lot["exit_day"],
        "code": lot["code"], "planned_shares": lot["planned_shares"],
        "actual_filled_shares": lot["shares"], "lot_size": 100,
        "entry_price": lot["entry_price"], "exit_price": lot["exit_price"],
        "buy_fee_cny": lot["buy_fee_cny"], "sell_fee_cny": lot["sell_fee_cny"],
        "fee_basis": lot["fee_basis"], "actual_fill_refs": [evidence_ref(capsule)],
        "realized_slices": lot["realized_slices"],
        "signal": signal,
    }


def _manifest(scope: str, experiment_id: str, events: list[dict], result_ref: dict,
              coverage_days: list[str], coverage_records: list[dict], *,
              initial_equity: str, initial_request_ref: dict, initial_run_ref: dict) -> dict:
    value = {
        "schema_version": "xiaocao-kol-risk-shadow-manifest.v1", "authority": 0,
        "experiment_id": experiment_id, "scope": scope,
        "initial_equity_cny": initial_equity,
        "initial_equity_source": {"request_ref": initial_request_ref, "run_ref": initial_run_ref},
        "coverage_days": coverage_days, "coverage_records": coverage_records,
        "events": events, "source_result": result_ref,
    }
    value["manifest_sha256"] = hashlib.sha256(canonical(value)).hexdigest()
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    result_path = args.source_dir / "result.json"
    index_path = args.source_dir / "input-index.json"
    result = _read(result_path)
    if result.get("input_index_sha256") != hashlib.sha256(index_path.read_bytes()).hexdigest():
        raise SystemExit("SEVEN_SESSION_INDEX_HASH_MISMATCH")
    output = args.output_dir.resolve()
    capsule_dir = output / "capsules"
    lots = {}
    entries, journal_head = validated_owned_trade_entries(EXEC)
    for day, code in BASELINE_LOTS:
        lots[(day, code)] = _lot(entries, journal_head, day, code)
    lots[PROFIT_COUNTEREXAMPLE] = _lot(entries, journal_head, *PROFIT_COUNTEREXAMPLE)
    capsules = {}
    for key, lot in lots.items():
        capsule = capsule_dir / f"{key[0]}-{key[1]}.json"
        write_once(capsule, lot)
        capsules[key] = capsule
    seven_days = ["2026-10-14", "2026-10-15", "2026-10-21", "2026-10-22",
                  "2026-12-02", "2026-12-04", "2026-12-07"]
    matched: dict[str, list[str]] = {}
    for day, code in BASELINE_LOTS:
        matched.setdefault(day, []).append(code)
    coverage = [{"day": day, "status": ("matched_closed_lot" if day in matched
                 else "no_matched_closed_new_buy"), "codes": matched.get(day, [])} for day in seven_days]
    baseline_events = []
    sensitivity_by_case: dict[str, list[dict]] = {}
    no_trigger = {
        "status": "no_trigger", "decision": "none", "scope": "code",
        "applicable_codes": [], "before_submit": False, "evidence_refs": [],
        "gaps": ["no_admitted_main_clock_effect_in_corrected_replay"],
    }
    for day, code in BASELINE_LOTS:
        baseline_events.append(_event(capsules[(day, code)], lots[(day, code)],
                                      {**no_trigger, "applicable_codes": [code]}))
    for trigger_day, node, scenario, trigger_code in CASES:
        scenario_events = []
        for day, code in BASELINE_LOTS:
            signal = (_signal(result, args.source_dir, trigger_day, node, scenario, trigger_code)
                      if (day, code) == (trigger_day, trigger_code)
                      else {**no_trigger, "applicable_codes": [code]})
            scenario_events.append(_event(capsules[(day, code)], lots[(day, code)], signal))
        sensitivity_by_case[f"{trigger_day}-{scenario}"] = scenario_events
    day, code = PROFIT_COUNTEREXAMPLE
    missing_signal = {
        "status": "missing", "decision": "none", "scope": "code",
        "applicable_codes": [code], "before_submit": False,
        "evidence_refs": [], "gaps": ["xiaocao_timed_source_missing_profit_counterexample_no_false_veto"],
    }
    counterexample = _event(capsules[(day, code)], lots[(day, code)], missing_signal)
    result_ref = evidence_ref(result_path)
    initial_equity, initial_request_ref, initial_run_ref = _initial_nav(seven_days[0])
    baseline = _manifest("historical_baseline", "seven-session-baseline-2026-12-15",
                         baseline_events, result_ref, seven_days, coverage,
                         initial_equity=initial_equity, initial_request_ref=initial_request_ref,
                         initial_run_ref=initial_run_ref)
    baseline_path = write_once(output / "historical-baseline-manifest.json", baseline)
    scenarios = []
    for name, scenario_events in sensitivity_by_case.items():
        value = _manifest("historical_sensitivity", f"seven-session-{name}",
                          scenario_events, result_ref, seven_days, coverage,
                          initial_equity=initial_equity, initial_request_ref=initial_request_ref,
                          initial_run_ref=initial_run_ref)
        path = write_once(output / f"historical-sensitivity-{name}-manifest.json", value)
        scenarios.append({"name": name, "path": str(path), "sha256": value["manifest_sha256"]})
    profit_equity, profit_request_ref, profit_run_ref = _initial_nav(day)
    profit = _manifest("historical_sensitivity", "profit-counterexample-2026-11-26",
                       [counterexample], result_ref, [day],
                       [{"day": day, "status": "profitable_closed_lot_missing_timed_source",
                         "code": code}], initial_equity=profit_equity,
                       initial_request_ref=profit_request_ref, initial_run_ref=profit_run_ref)
    profit_path = write_once(output / "profit-counterexample-manifest.json", profit)
    print(json.dumps({
        "status": "sealed", "authority": 0,
        "baseline_manifest": str(baseline_path), "baseline_manifest_sha256": baseline["manifest_sha256"],
        "sensitivity_scenarios": scenarios, "profit_counterexample_manifest": str(profit_path),
        "profit_counterexample_manifest_sha256": profit["manifest_sha256"],
        "event_count": len(baseline_events), "production_mutations": 0,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
