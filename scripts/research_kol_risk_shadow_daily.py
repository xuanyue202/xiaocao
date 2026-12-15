#!/usr/bin/env python3
"""Prepare, record and settle future-blind daily Xiaocao A/B/C shadow replays."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.kol.morning_snapshot import DEFAULT_ROOT, read_live_revision_as_of
from xiaocao.research.kol_risk_shadow import (
    canonical, evaluate, evidence_ref, validated_owned_trade_entries, write_once,
)


ROOT = Path(__file__).resolve().parents[1]
EXEC = ROOT / "output/live/book_b_live_execution"
DEFAULT_OUTPUT = DEFAULT_ROOT / "shadow_daily"


def _read(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("KOL_RISK_DAILY_JSON_OBJECT_REQUIRED")
    return value


def _digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _checked_ref(value: object) -> Path:
    if not isinstance(value, dict) or set(value) != {"path", "sha256"}:
        raise ValueError("KOL_RISK_DAILY_EVIDENCE_REF_INVALID")
    path = Path(str(value["path"]))
    if path.is_symlink() or not path.is_file():
        raise ValueError("KOL_RISK_DAILY_EVIDENCE_REF_INVALID")
    if hashlib.sha256(path.read_bytes()).hexdigest() != value["sha256"]:
        raise ValueError("KOL_RISK_DAILY_EVIDENCE_HASH_MISMATCH")
    return path


def _aware(value: object) -> datetime:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("KOL_RISK_DAILY_TIME_INVALID") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("KOL_RISK_DAILY_TIME_INVALID")
    return result


def _validate_original_request(path: Path, request: dict, day: str) -> None:
    unsigned = {key: value for key, value in request.items()
                if key not in {"request_id", "request_sha256"}}
    identifier = request.get("request_sha256")
    if (identifier != _digest(unsigned) or request.get("request_id") != identifier
            or path.name != f"{identifier}.request.json" or request.get("trade_date") != day):
        raise ValueError("KOL_RISK_DAILY_ORIGINAL_REQUEST_HASH_INVALID")


def _validate_shadow_request(path: Path, request: dict) -> None:
    unsigned = {key: value for key, value in request.items() if key != "request_sha256"}
    identifier = request.get("request_sha256")
    if identifier != _digest(unsigned):
        raise ValueError("KOL_RISK_DAILY_REQUEST_HASH_INVALID")
    if path.name != f"request-{identifier}.json":
        raise ValueError("KOL_RISK_DAILY_REQUEST_HASH_INVALID")


def _validate_response(request: dict, response: dict) -> list[dict]:
    required = {"schema_version", "authority", "request_sha256", "model_id", "model_thread_id",
                "assessed_at", "decisions", "gaps"}
    if (set(response) != required or response.get("schema_version") != "xiaocao-kol-risk-shadow-response.v1"
            or response.get("authority") != 0 or response.get("request_sha256") != request["request_sha256"]
            or not isinstance(response.get("model_id"), str) or not response["model_id"].strip()
            or not isinstance(response.get("model_thread_id"), str)
            or not response["model_thread_id"].strip()):
        raise ValueError("KOL_RISK_DAILY_RESPONSE_INVALID")
    decisions = response.get("decisions")
    baseline_codes = request.get("baseline_codes")
    if (not isinstance(baseline_codes, list) or len(baseline_codes) != len(set(baseline_codes))
            or not isinstance(decisions, list) or len(decisions) != len(baseline_codes)
            or [row.get("code") for row in decisions] != baseline_codes
            or len({row.get("code") for row in decisions}) != len(decisions)):
        raise ValueError("KOL_RISK_DAILY_RESPONSE_COVERAGE_INVALID")
    _aware(response["assessed_at"])
    if (not isinstance(response["gaps"], list)
            or any(not isinstance(item, str) for item in response["gaps"])):
        raise ValueError("KOL_RISK_DAILY_RESPONSE_INVALID")
    view_ids = {str(index + 1) for index, _ in enumerate(request["morning_snapshot"]["views"])}
    for row in decisions:
        if (set(row) != {"code", "action", "reason", "view_ids"}
                or row["action"] not in {"keep", "veto_new_buy"}
                or not isinstance(row["reason"], str) or not row["reason"].strip()
                or not isinstance(row["view_ids"], list)
                or any(not isinstance(item, str) for item in row["view_ids"])
                or len(row["view_ids"]) != len(set(row["view_ids"]))
                or not set(row["view_ids"]) <= view_ids
                or (row["action"] == "veto_new_buy" and not row["view_ids"])):
            raise ValueError("KOL_RISK_DAILY_RESPONSE_DECISION_INVALID")
    return decisions


def _signal_value(request_path: Path, response_path: Path,
                  request: dict, response: dict) -> dict:
    decisions = _validate_response(request, response)
    value = {
        "schema_version": "xiaocao-kol-risk-shadow-signal.v1", "authority": 0,
        "day": request["day"], "request": evidence_ref(request_path),
        "response": evidence_ref(response_path), "request_sha256": request["request_sha256"],
        "decision_as_of": request["decision_as_of"], "snapshot": request["morning_snapshot"],
        "model_id": response["model_id"], "model_thread_id": response["model_thread_id"],
        "assessed_at": response["assessed_at"], "decisions": decisions,
        "gaps": list(response["gaps"]) + ["historical_counterfactual_model_latency_not_committed"],
    }
    value["signal_sha256"] = _digest(value)
    return value


def _write_gap(day: str, output: Path, run_path: Path, *, reason: str,
               request_path: Path | None = None, cutoff: datetime | None = None,
               snapshot: dict | None = None) -> dict:
    value = {
        "schema_version": "xiaocao-kol-risk-daily-gap.v1", "authority": 0,
        "day": day, "status": "no_model", "reason": reason,
        "cutoff": cutoff.isoformat() if cutoff is not None else None,
        "snapshot_status": (snapshot or {}).get("status"),
        "snapshot_gaps": (snapshot or {}).get("gaps", []),
        "run_ref": evidence_ref(run_path),
        "request_ref": evidence_ref(request_path) if request_path is not None else None,
    }
    value["receipt_sha256"] = _digest(value)
    path = write_once(output / day / f"gap-{value['receipt_sha256']}.json", value)
    return {"status": "no_model", "reason": reason, "path": str(path)}


def _validated_baseline(run: dict, day: str, request_path: Path, request: dict) -> list[str]:
    rendezvous = run.get("review_rendezvous") or {}
    if (run.get("trade_date") != day
            or Path(str(rendezvous.get("request_path", ""))).resolve() != request_path.resolve()
            or rendezvous.get("request_sha256") != request["request_sha256"]
            or rendezvous.get("request_id") != request["request_id"]):
        raise ValueError("KOL_RISK_DAILY_RUN_REQUEST_BINDING_INVALID")
    adjudication = run.get("strategy_adjudication")
    if not isinstance(adjudication, dict):
        raise ValueError("KOL_RISK_DAILY_ADJUDICATION_INVALID")
    unsigned = {key: value for key, value in adjudication.items() if key != "receipt_sha256"}
    if adjudication.get("receipt_sha256") != _digest(unsigned):
        raise ValueError("KOL_RISK_DAILY_ADJUDICATION_INVALID")
    baseline = adjudication.get("baseline_codes")
    if not isinstance(baseline, list) or any(not isinstance(code, str) for code in baseline):
        raise ValueError("KOL_RISK_DAILY_ADJUDICATION_INVALID")
    return list(baseline)


def prepare(day: str, output: Path, inbox: Path) -> dict:
    run_path = EXEC / "runs" / f"{day}.json"
    run = _read(run_path)
    if run.get("trade_date") != day:
        raise ValueError("KOL_RISK_DAILY_RUN_DATE_INVALID")
    rendezvous = run.get("review_rendezvous") or {}
    request_path = Path(str(rendezvous.get("request_path", "")))
    if not request_path.is_file():
        return _write_gap(day, output, run_path, reason="ORIGINAL_REVIEW_REQUEST_MISSING")
    request = _read(request_path)
    _validate_original_request(request_path, request, day)
    baseline_codes = _validated_baseline(run, day, request_path, request)
    cutoff_values = [rendezvous.get("review_wait_until"), rendezvous.get("completed_at")]
    cutoff_values = [value for value in cutoff_values if value]
    if not cutoff_values:
        return _write_gap(day, output, run_path, reason="ORIGINAL_REVIEW_CUTOFF_MISSING",
                          request_path=request_path)
    cutoff = min(_aware(value) for value in cutoff_values)
    action_times = []
    for row in run.get("submission_observations") or []:
        for key in ("claimed_at", "submitted_at", "counter_acceptance_proven_at"):
            if row.get(key):
                action_times.append(_aware(row[key]))
    if action_times:
        cutoff = min(cutoff, min(action_times))
    snapshot = read_live_revision_as_of(day, as_of=cutoff, root=inbox)
    candidate_rows = request.get("candidates") or []
    if (not isinstance(candidate_rows, list)
            or any(not isinstance(row, dict) or not isinstance(row.get("code"), str)
                   for row in candidate_rows)):
        raise ValueError("KOL_RISK_DAILY_CANDIDATES_INVALID")
    candidate_codes = [row["code"] for row in candidate_rows]
    if (len(candidate_codes) != len(set(candidate_codes))
            or len(baseline_codes) != len(set(baseline_codes))
            or any(code not in set(candidate_codes) for code in baseline_codes)):
        raise ValueError("KOL_RISK_DAILY_CANDIDATE_COVERAGE_INVALID")
    candidates = {row["code"]: row for row in candidate_rows}
    if snapshot.get("status") != "available" or not baseline_codes:
        return _write_gap(
            day, output, run_path,
            reason=("NO_POINT_IN_TIME_LIVE_REVISION" if snapshot.get("status") != "available"
                    else "NO_BASELINE_NEW_BUY"),
            request_path=request_path, cutoff=cutoff, snapshot=snapshot,
        )
    packet = {
        "schema_version": "xiaocao-kol-risk-shadow-request.v1", "authority": 0,
        "day": day, "decision_as_of": cutoff.isoformat(),
        "timing_basis": "post_close_counterfactual_bound_to_original_cutoff",
        "baseline_codes": baseline_codes,
        "candidates": [candidates[code] for code in baseline_codes],
        "morning_snapshot": snapshot,
        "instructions": {
            "actions": ["keep", "veto_new_buy"],
            "veto_only_for_explicit_applicable_empty_position_distribution_or_avoid_high_risk": True,
            "no_future_fills_prices_or_outcomes": True,
            "all_codes_must_be_decided": True,
            "remaining_cash_not_reallocated": True,
        },
        # Do not expose the completed run file to the post-close model: it
        # contains later submission/outcome facts.  The original request is the
        # complete point-in-time model evidence; the run is used locally only
        # to find its original cutoff and baseline selector result.
        "evidence": {"request_ref": evidence_ref(request_path),
                     "run_ref": evidence_ref(run_path),
                     "adjudication_receipt_sha256": run["strategy_adjudication"]["receipt_sha256"]},
    }
    packet["request_sha256"] = _digest(packet)
    path = write_once(output / day / f"request-{packet['request_sha256']}.json", packet)
    return {"status": "model_required", "request_path": str(path),
            "request_sha256": packet["request_sha256"], "day": day}


def record(request_path: Path, response_path: Path, output: Path) -> dict:
    request = _read(request_path)
    response = _read(response_path)
    _validate_shadow_request(request_path, request)
    value = _signal_value(request_path, response_path, request, response)
    path = write_once(output / request["day"] / f"signal-{value['signal_sha256']}.json", value)
    return {"status": "recorded", "signal_path": str(path), "signal_sha256": value["signal_sha256"]}


def _lot_evidence(entries: list[dict], journal_head: str, day: str, code: str) -> dict:
    lot_id = f"book-b:{day}:{code}:BUY"
    rows = [row for row in entries if row.get("lot_id") == lot_id]
    buys = [row for row in rows if row.get("kind") == "BUY"]
    sells = [row for row in rows if row.get("kind") == "SELL"]
    if not buys:
        return {"status": "invalid", "reason": "SELL_WITHOUT_OWNED_BUY"} if sells else {
            "status": "no_buy", "reason": "NO_OWNED_BUY"}
    buy_shares = sum(row.get("shares", 0) for row in buys)
    sell_shares = sum(row.get("shares", 0) for row in sells)
    if (any(isinstance(row.get("shares"), bool) or not isinstance(row.get("shares"), int)
            or row["shares"] <= 0 for row in buys + sells)
            or sell_shares > buy_shares):
        return {"status": "invalid", "reason": "LOT_SHARE_CHAIN_INVALID"}
    fee_bases = {row.get("fee_basis") for row in buys + sells}
    intent_hashes = {row.get("intent_sha256") for row in buys}
    if len(fee_bases) != 1 or len(intent_hashes) != 1:
        return {"status": "invalid", "reason": "LOT_FEE_OR_INTENT_CONFLICT"}

    def aggregate(parts: list[dict]) -> dict:
        shares = sum(row["shares"] for row in parts)
        notionals = []
        dates = []
        for row in parts:
            source = row.get("source") or {}
            raw = source.get("fill_notional")
            if raw is None:
                raw = Decimal(str(source["fill_price"])) * row["shares"]
            notional = Decimal(str(raw))
            if notional <= 0:
                raise ValueError("KOL_RISK_DAILY_FILL_NOTIONAL_INVALID")
            notionals.append(notional)
            dates.append(str(source.get("trade_date", "")))
        if any(not value for value in dates):
            raise ValueError("KOL_RISK_DAILY_TRADE_DATE_INVALID")
        total = sum(notionals, Decimal(0))
        return {
            "shares": shares,
            "fee_cents": sum(int(row["fee_cents"]) for row in parts),
            "fee_basis": next(iter(fee_bases)),
            "source": {"fill_notional": str(total), "fill_price": str(total / Decimal(shares)),
                       "trade_date": max(dates), "trade_dates": dates},
            "entry_hashes": [row["entry_hash"] for row in parts],
        }

    planned = None
    for path in (EXEC / "plan_intents").glob("*.json"):
        value = _read(path)
        if (value.get("plan_id") == lot_id
                and value.get("plan_hash") == next(iter(intent_hashes))):
            planned = (value.get("plan") or {}).get("shares")
            break
    if isinstance(planned, bool) or not isinstance(planned, int) or planned < buy_shares:
        return {"status": "invalid", "reason": "LOT_PLAN_EVIDENCE_INVALID"}
    if sell_shares < buy_shares:
        return {"status": "open", "reason": "OWNED_BUY_NOT_FULLY_EXITED",
                "owned_shares": buy_shares, "sold_shares": sell_shares}
    buy = aggregate(buys)
    sell = aggregate(sells)
    by_exit_day: dict[str, dict] = {}
    for row in sells:
        day_value = str(row["source"]["trade_date"])
        bucket = by_exit_day.setdefault(day_value, {"exit_day": day_value, "shares": 0,
                                                    "exit_notional_cny": Decimal(0),
                                                    "sell_fee_cny": Decimal(0)})
        bucket["shares"] += row["shares"]
        raw_notional = row["source"].get("fill_notional")
        if raw_notional is None:
            raw_notional = Decimal(str(row["source"]["fill_price"])) * row["shares"]
        bucket["exit_notional_cny"] += Decimal(str(raw_notional))
        bucket["sell_fee_cny"] += Decimal(row["fee_cents"]) / 100
    realized_slices = [{**value, "exit_notional_cny": str(value["exit_notional_cny"]),
                        "sell_fee_cny": str(value["sell_fee_cny"])}
                       for _, value in sorted(by_exit_day.items())]
    lot = {"lot_id": lot_id, "rows": rows, "buy": buy, "sell": sell,
           "planned_shares": planned, "realized_slices": realized_slices,
           "journal_head_sha256": journal_head}
    return {"status": "closed", "lot": lot}


def refresh(output: Path) -> dict:
    signals = sorted(output.glob("*/signal-*.json"))
    gaps = sorted(output.glob("*/gap-*.json"))
    if not signals and not gaps:
        return {"status": "no_coverage", "authority": 0}
    events = []
    coverage_by_day: dict[str, dict] = {}
    initial_by_day: dict[str, set[str]] = {}
    for gap_path in gaps:
        gap = _read(gap_path)
        unsigned = {key: value for key, value in gap.items() if key != "receipt_sha256"}
        if (gap.get("schema_version") != "xiaocao-kol-risk-daily-gap.v1"
                or gap.get("authority") != 0 or gap.get("receipt_sha256") != _digest(unsigned)
                or gap_path.name != f"gap-{gap.get('receipt_sha256')}.json"):
            raise ValueError("KOL_RISK_DAILY_GAP_INVALID")
        run_path = _checked_ref(gap["run_ref"])
        run = _read(run_path)
        if run.get("trade_date") != gap.get("day"):
            raise ValueError("KOL_RISK_DAILY_GAP_RUN_BINDING_INVALID")
        if gap.get("request_ref") is not None:
            request_path = _checked_ref(gap["request_ref"])
            request = _read(request_path)
            _validate_original_request(request_path, request, gap["day"])
            _validated_baseline(run, gap["day"], request_path, request)
            initial_by_day.setdefault(gap["day"], set()).add(
                str(request["account_facts"]["settled_nav"]))
        elif gap.get("reason") != "ORIGINAL_REVIEW_REQUEST_MISSING":
            raise ValueError("KOL_RISK_DAILY_GAP_RUN_BINDING_INVALID")
        snapshot_gaps = gap.get("snapshot_gaps", [])
        if not isinstance(snapshot_gaps, list) or any(not isinstance(item, str) for item in snapshot_gaps):
            raise ValueError("KOL_RISK_DAILY_GAP_INVALID")
        candidate = {
            "day": gap["day"], "status": "gap", "reason": gap["reason"],
            "cutoff": gap["cutoff"],
            "gaps": [gap["reason"], *snapshot_gaps],
            "gap_receipts": [evidence_ref(gap_path)],
        }
        current = coverage_by_day.get(gap["day"])
        candidate_cutoff = _aware(candidate["cutoff"]) if candidate["cutoff"] else None
        current_cutoff = (_aware(current["cutoff"])
                          if current is not None and current.get("cutoff") else None)
        if (current is None or candidate_cutoff is not None
                and (current_cutoff is None or candidate_cutoff < current_cutoff)):
            if current is not None:
                candidate["superseded_gap_receipts"] = current["gap_receipts"] + current.get(
                    "superseded_gap_receipts", [])
            coverage_by_day[gap["day"]] = candidate
        elif (candidate_cutoff == current_cutoff
              and candidate["reason"] != current["reason"]):
            coverage_by_day[gap["day"]] = {
                "day": gap["day"], "status": "gap_conflict", "cutoff": gap["cutoff"],
                "reason": "CONFLICTING_GAP_RECEIPTS", "gaps": ["conflicting_gap_receipts"],
                "gap_receipts": current["gap_receipts"] + candidate["gap_receipts"],
            }
        else:
            current.setdefault("superseded_gap_receipts", []).extend(candidate["gap_receipts"])

    signals_by_day: dict[str, list[tuple[Path, dict]]] = {}
    for signal_path in signals:
        signal = _read(signal_path)
        unsigned = {key: value for key, value in signal.items() if key != "signal_sha256"}
        if (signal.get("schema_version") != "xiaocao-kol-risk-shadow-signal.v1"
                or signal.get("authority") != 0 or signal.get("signal_sha256") != _digest(unsigned)
                or signal_path.name != f"signal-{signal.get('signal_sha256')}.json"):
            raise ValueError("KOL_RISK_DAILY_SIGNAL_INVALID")
        request_path = _checked_ref(signal["request"])
        request = _read(request_path)
        _validate_shadow_request(request_path, request)
        response_path = _checked_ref(signal["response"])
        response = _read(response_path)
        if signal != _signal_value(request_path, response_path, request, response):
            raise ValueError("KOL_RISK_DAILY_SIGNAL_BINDING_INVALID")
        original_path = _checked_ref(request["evidence"]["request_ref"])
        original_request = _read(original_path)
        _validate_original_request(original_path, original_request, signal["day"])
        run_path = _checked_ref(request["evidence"]["run_ref"])
        run = _read(run_path)
        baseline = _validated_baseline(run, signal["day"], original_path, original_request)
        if (baseline != request["baseline_codes"]
                or request["evidence"].get("adjudication_receipt_sha256")
                != run["strategy_adjudication"]["receipt_sha256"]):
            raise ValueError("KOL_RISK_DAILY_RUN_REQUEST_BINDING_INVALID")
        initial_by_day.setdefault(signal["day"], set()).add(
            str(original_request["account_facts"]["settled_nav"]))
        signals_by_day.setdefault(signal["day"], []).append((signal_path, signal))

    entries, journal_head = (validated_owned_trade_entries(EXEC)
                             if signals_by_day else ([], ""))
    for day in sorted(signals_by_day):
        candidates = signals_by_day[day]
        if len(candidates) != 1:
            coverage_by_day[day] = {
                "day": day, "status": "signal_conflict",
                "reason": "MULTIPLE_VALID_MODEL_RESPONSES",
                "gaps": ["multiple_valid_model_responses"],
                "signal_receipts": [evidence_ref(path) for path, _ in candidates],
            }
            continue
        signal_path, signal = candidates[0]
        pending = []
        no_fill = []
        invalid_lots = []
        day_event_count = 0
        for decision in signal["decisions"]:
                lot_state = _lot_evidence(entries, journal_head, signal["day"], decision["code"])
                if lot_state["status"] != "closed":
                    if lot_state["status"] == "open":
                        pending.append(decision["code"])
                    elif lot_state["status"] == "no_buy":
                        no_fill.append(decision["code"])
                    else:
                        invalid_lots.append({"code": decision["code"],
                                             "reason": lot_state["reason"]})
                    continue
                lot = lot_state["lot"]
                capsule = output / signal["day"] / f"lot-{hashlib.sha256(canonical(lot)).hexdigest()}.json"
                write_once(capsule, lot)
                snapshot = signal["snapshot"]
                source = snapshot["source"]
                available = max(datetime.fromisoformat(str(value).replace("Z", "+00:00")) for value in
                                (source["received_at"], source["acked_at"], snapshot["observed_at"])).isoformat()
                admitted = decision["action"] == "veto_new_buy"
                events.append({
                    "event_id": lot["lot_id"], "day": signal["day"],
                    "exit_day": lot["sell"]["source"]["trade_date"], "code": decision["code"],
                    "planned_shares": lot["planned_shares"], "actual_filled_shares": lot["buy"]["shares"],
                    "lot_size": 100, "entry_price": str(lot["buy"]["source"]["fill_price"]),
                    "exit_price": str(lot["sell"]["source"]["fill_price"]),
                    "buy_fee_cny": str(Decimal(lot["buy"]["fee_cents"]) / 100),
                    "sell_fee_cny": str(Decimal(lot["sell"]["fee_cents"]) / 100),
                    "fee_basis": lot["buy"]["fee_basis"], "actual_fill_refs": [evidence_ref(capsule)],
                    "realized_slices": lot["realized_slices"],
                    "signal": {"status": "admitted" if admitted else "no_trigger",
                               "decision": "veto_new_buy" if admitted else "none", "scope": "code",
                               "applicable_codes": [decision["code"]], "before_submit": admitted,
                               "available_at": available, "review_cutoff": signal["decision_as_of"],
                               "expires_at": snapshot["expires_at"],
                               "time_evidence_mode": "historical_counterfactual",
                               "evidence_refs": [evidence_ref(signal_path)], "gaps": signal["gaps"]},
                })
                day_event_count += 1
        prior_gap = coverage_by_day.get(signal["day"])
        status = ("invalid_lot_evidence" if invalid_lots else
                  "pending_exit" if pending else "no_owned_fill" if no_fill and not day_event_count
                  else "settled_with_unfilled_candidates" if no_fill else "settled")
        coverage_by_day[signal["day"]] = {
            "day": signal["day"], "status": status,
            "pending_codes": pending, "no_owned_fill_codes": no_fill,
            "invalid_lots": invalid_lots,
            "gaps": ((["recovered_after_gap_receipt"] if prior_gap else [])
                     + (["no_owned_fill_evidence"] if no_fill else [])
                     + (["invalid_lot_evidence"] if invalid_lots else [])),
            "prior_gap_receipts": ((prior_gap.get("gap_receipts", [])
                                    + prior_gap.get("superseded_gap_receipts", []))
                                   if prior_gap else []),
        }
    coverage = [coverage_by_day[day] for day in sorted(coverage_by_day)]
    earliest = min(coverage_by_day)
    if earliest not in initial_by_day:
        index = {"schema_version": "xiaocao-kol-risk-shadow-coverage.v1", "authority": 0,
                 "status": "not_evaluated_initial_equity_missing",
                 "coverage_days": [row["day"] for row in coverage],
                 "coverage_records": coverage}
        index["coverage_sha256"] = _digest(index)
        path = write_once(output / "series" / f"coverage-{index['coverage_sha256']}.json", index)
        return {"status": "coverage_gap", "authority": 0, "coverage_path": str(path),
                "reason": "EARLIEST_COVERAGE_INITIAL_EQUITY_MISSING"}
    if len(initial_by_day[earliest]) != 1:
        raise ValueError("KOL_RISK_DAILY_INITIAL_EQUITY_CONFLICT")
    initial = next(iter(initial_by_day[earliest]))
    manifest = {"schema_version": "xiaocao-kol-risk-shadow-manifest.v1", "authority": 0,
                "experiment_id": "daily-shadow-series", "scope": "prospective_daily_shadow",
                "initial_equity_cny": initial, "coverage_days": [row["day"] for row in coverage],
                "coverage_records": coverage, "events": events}
    manifest["manifest_sha256"] = _digest(manifest)
    manifest_path = write_once(output / "series" / f"manifest-{manifest['manifest_sha256']}.json", manifest)
    report = evaluate(manifest)
    report_path = write_once(output / "series" / f"report-{report['report_sha256']}.json", report)
    return {"status": "recorded", "manifest_path": str(manifest_path),
            "report_path": str(report_path), "report_sha256": report["report_sha256"],
            "pending_days": sum(row["status"] == "pending_exit" for row in coverage),
            "gap_days": sum(row["status"] in {
                "gap", "gap_conflict", "signal_conflict", "no_owned_fill",
                "invalid_lot_evidence",
            } for row in coverage)}


def _require_cli_output_root(output: Path) -> None:
    expected = DEFAULT_OUTPUT.resolve()
    candidate = output.expanduser().resolve()
    if candidate != expected:
        raise ValueError("KOL_RISK_DAILY_PRIVATE_OUTPUT_ROOT_REQUIRED")
    raw = DEFAULT_OUTPUT.expanduser().absolute()
    if any(part.exists() and part.is_symlink() for part in (raw, *raw.parents)):
        raise ValueError("KOL_RISK_DAILY_PRIVATE_OUTPUT_ROOT_REQUIRED")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "record", "refresh"))
    parser.add_argument("--date")
    parser.add_argument("--request", type=Path)
    parser.add_argument("--response", type=Path)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--inbox-root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    try:
        _require_cli_output_root(args.output_root)
        if args.command == "prepare":
            if not args.date:
                raise ValueError("DATE_REQUIRED")
            day = (datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
                   if args.date == "today" else args.date)
            result = prepare(day, args.output_root, args.inbox_root)
        elif args.command == "record":
            if args.request is None or args.response is None:
                raise ValueError("REQUEST_AND_RESPONSE_REQUIRED")
            result = record(args.request, args.response, args.output_root)
        else:
            result = refresh(args.output_root)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "deferred", "authority": 0,
                          "reason": str(exc) or type(exc).__name__}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
