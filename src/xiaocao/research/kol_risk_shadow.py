"""Deterministic A/B/C ledgers for sealed Xiaocao morning-risk judgments.

The semantic judgment is an input receipt, never trading authority.  This module
only evaluates an already sealed, point-in-time manifest after the business day.
It cannot submit orders, mutate production ledgers, or infer a signal from text.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from typing import Any


SCHEMA = "xiaocao-kol-risk-shadow-manifest.v1"
REPORT_SCHEMA = "xiaocao-kol-risk-shadow-report.v1"
SIGNAL_STATUSES = {"admitted", "no_trigger", "expired", "late", "conflict", "missing"}
ARMS = ("A", "B", "C")


def canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def evidence_ref(path: Path) -> dict[str, str]:
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError("KOL_RISK_SHADOW_EVIDENCE_REGULAR_FILE_REQUIRED")
    return {"path": str(candidate.resolve()), "sha256": sha256(candidate.read_bytes())}


def validated_owned_trade_entries(root: Path) -> tuple[list[dict[str, Any]], str]:
    """Return BUY/SELL journal rows only after both ownership and journal replay.

    The accounting database alone is not source proof.  ``replay_owned`` first
    validates the immutable ownership chain, plan intents and execution-fill
    coverage; ``_entries`` then validates every journal predecessor, hash,
    posting and balance before the two independently derived bodies are bound.
    """
    from xiaocao.live.book_b_accounting import DATABASE, _entries, replay_owned

    state = Path(root)
    database = state / DATABASE
    if database.is_symlink() or not database.is_file():
        raise ValueError("KOL_RISK_SHADOW_ACCOUNTING_DATABASE_INVALID")
    owned = replay_owned(state)
    with sqlite3.connect(f"file:{database.resolve()}?mode=ro", uri=True) as db:
        journal = _entries(db)
    if not journal:
        raise ValueError("KOL_RISK_SHADOW_ACCOUNTING_JOURNAL_EMPTY")
    actual = {
        row["source_id"]: {key: value for key, value in row.items() if key != "entry_hash"}
        for row in journal if row.get("kind") in {"BUY", "SELL"}
    }
    expected = {row["source_id"]: row for row in owned.entries}
    if actual != expected:
        raise ValueError("KOL_RISK_SHADOW_OWNED_TRADE_BINDING_INVALID")
    return ([row for row in journal if row.get("kind") in {"BUY", "SELL"}],
            journal[-1]["entry_hash"])


def _read_ref(value: Any) -> bytes:
    if not isinstance(value, dict) or set(value) != {"path", "sha256"}:
        raise ValueError("KOL_RISK_SHADOW_EVIDENCE_REF_INVALID")
    path = Path(value["path"])
    if path.is_symlink() or not path.is_file() or sha256(path.read_bytes()) != value["sha256"]:
        raise ValueError("KOL_RISK_SHADOW_EVIDENCE_HASH_MISMATCH")
    return path.read_bytes()


def _aware(value: Any) -> datetime:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("KOL_RISK_SHADOW_TIME_INVALID") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("KOL_RISK_SHADOW_TIME_INVALID")
    return result


def _money(value: Any) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError("KOL_RISK_SHADOW_MONEY_INVALID") from exc
    if not result.is_finite():
        raise ValueError("KOL_RISK_SHADOW_MONEY_INVALID")
    return result.quantize(Decimal("0.01"))


def _decimal(value: Any) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError("KOL_RISK_SHADOW_NUMBER_INVALID") from exc
    if not result.is_finite():
        raise ValueError("KOL_RISK_SHADOW_NUMBER_INVALID")
    return result


def _validate_signal(signal: Any, *, code: str) -> tuple[bool, list[str]]:
    if not isinstance(signal, dict) or signal.get("status") not in SIGNAL_STATUSES:
        raise ValueError("KOL_RISK_SHADOW_SIGNAL_INVALID")
    refs = signal.get("evidence_refs")
    if not isinstance(refs, list):
        raise ValueError("KOL_RISK_SHADOW_SIGNAL_INVALID")
    for ref in refs:
        _read_ref(ref)
    gaps = signal.get("gaps")
    if not isinstance(gaps, list) or any(not isinstance(item, str) for item in gaps):
        raise ValueError("KOL_RISK_SHADOW_SIGNAL_INVALID")
    if signal["status"] != "admitted":
        return False, gaps
    if (
        signal.get("decision") != "veto_new_buy"
        or signal.get("scope") not in {"batch", "code"}
        or signal.get("before_submit") is not True
        or signal.get("applicable_codes") not in ([code], ["*"])
        or not refs
    ):
        raise ValueError("KOL_RISK_SHADOW_ADMITTED_SIGNAL_INVALID")
    available = _aware(signal.get("available_at"))
    cutoff = _aware(signal.get("review_cutoff"))
    expires = _aware(signal.get("expires_at"))
    mode = signal.get("time_evidence_mode")
    if mode == "live_actual":
        observed = _aware(signal.get("observed_at"))
        received = _aware(signal.get("received_at"))
        acked = _aware(signal.get("acked_at"))
        if max(observed, received, acked) > available:
            raise ValueError("KOL_RISK_SHADOW_ADMITTED_SIGNAL_TIME_INVALID")
    elif mode == "historical_counterfactual":
        if any(key in signal for key in ("observed_at", "received_at", "acked_at")):
            raise ValueError("KOL_RISK_SHADOW_HISTORICAL_CLOCK_CLAIM_FORBIDDEN")
        if "historical_counterfactual_model_latency_not_committed" not in gaps:
            raise ValueError("KOL_RISK_SHADOW_HISTORICAL_CLOCK_GAP_REQUIRED")
    else:
        raise ValueError("KOL_RISK_SHADOW_TIME_EVIDENCE_MODE_INVALID")
    if available > cutoff or available >= expires:
        raise ValueError("KOL_RISK_SHADOW_ADMITTED_SIGNAL_TIME_INVALID")
    return True, gaps


def _event_result(event: dict[str, Any]) -> dict[str, Any]:
    required = {
        "event_id", "day", "exit_day", "code", "planned_shares", "actual_filled_shares",
        "lot_size", "entry_price", "exit_price", "buy_fee_cny", "sell_fee_cny",
        "fee_basis", "actual_fill_refs", "realized_slices", "signal",
    }
    if set(event) != required:
        raise ValueError("KOL_RISK_SHADOW_EVENT_SCHEMA_INVALID")
    planned = event["planned_shares"]
    filled = event["actual_filled_shares"]
    lot = event["lot_size"]
    if any(isinstance(value, bool) or not isinstance(value, int) for value in (planned, filled, lot)):
        raise ValueError("KOL_RISK_SHADOW_SHARE_INVALID")
    if planned < 0 or filled <= 0 or lot <= 0 or filled > planned:
        raise ValueError("KOL_RISK_SHADOW_SHARE_INVALID")
    refs = event["actual_fill_refs"]
    if not isinstance(refs, list) or (filled > 0 and not refs):
        raise ValueError("KOL_RISK_SHADOW_FILL_EVIDENCE_REQUIRED")
    for ref in refs:
        _read_ref(ref)
    admitted, gaps = _validate_signal(event["signal"], code=event["code"])
    half = ((Decimal(planned) * Decimal("0.5") / Decimal(lot)).to_integral_value(
        rounding=ROUND_FLOOR) * Decimal(lot))
    shares = {
        "A": filled,
        "B": 0 if admitted else filled,
        "C": min(filled, int(half)) if admitted else filled,
    }
    entry = _decimal(event["entry_price"])
    buy_fee = _money(event["buy_fee_cny"])
    sell_fee = _money(event["sell_fee_cny"])
    slices = event["realized_slices"]
    if not isinstance(slices, list) or not slices:
        raise ValueError("KOL_RISK_SHADOW_REALIZED_SLICES_INVALID")
    parsed_slices = []
    for item in slices:
        if not isinstance(item, dict) or set(item) != {
                "exit_day", "shares", "exit_notional_cny", "sell_fee_cny"}:
            raise ValueError("KOL_RISK_SHADOW_REALIZED_SLICES_INVALID")
        slice_shares = item["shares"]
        if isinstance(slice_shares, bool) or not isinstance(slice_shares, int) or slice_shares <= 0:
            raise ValueError("KOL_RISK_SHADOW_REALIZED_SLICES_INVALID")
        notional = _decimal(item["exit_notional_cny"])
        fee = _money(item["sell_fee_cny"])
        if notional <= 0 or fee < 0 or not isinstance(item["exit_day"], str):
            raise ValueError("KOL_RISK_SHADOW_REALIZED_SLICES_INVALID")
        parsed_slices.append((item["exit_day"], slice_shares, notional, fee))
    if (sum(item[1] for item in parsed_slices) != filled
            or sum((item[3] for item in parsed_slices), Decimal(0)) != sell_fee
            or max(item[0] for item in parsed_slices) != event["exit_day"]):
        raise ValueError("KOL_RISK_SHADOW_REALIZED_SLICES_INVALID")
    exit_notional = sum((item[2] for item in parsed_slices), Decimal(0))
    if _decimal(event["exit_price"]) != exit_notional / Decimal(filled):
        raise ValueError("KOL_RISK_SHADOW_REALIZED_SLICES_INVALID")
    arm_values: dict[str, dict[str, Any]] = {}
    for arm in ARMS:
        arm_shares = shares[arm]
        ratio = Decimal(arm_shares) / Decimal(filled) if filled else Decimal(0)
        remaining = arm_shares
        raw_by_day: dict[str, Decimal] = {}
        for exit_day, slice_shares, notional, slice_fee in parsed_slices:
            allocated = min(remaining, slice_shares)
            remaining -= allocated
            if allocated == 0:
                continue
            allocated_ratio = Decimal(allocated) / Decimal(slice_shares)
            raw = ((notional / Decimal(slice_shares) - entry) * Decimal(allocated)
                   - slice_fee * allocated_ratio
                   - buy_fee * (Decimal(allocated) / Decimal(filled)))
            raw_by_day[exit_day] = raw_by_day.get(exit_day, Decimal(0)) + raw
        if remaining:
            raise ValueError("KOL_RISK_SHADOW_REALIZED_SLICES_INVALID")
        pnl = sum(raw_by_day.values(), Decimal(0)).quantize(Decimal("0.01"))
        realized = [{"exit_day": day, "net_pnl_cny": str(value.quantize(Decimal("0.01")))}
                    for day, value in sorted(raw_by_day.items())]
        if realized:
            rounded = sum((_money(row["net_pnl_cny"]) for row in realized), Decimal(0))
            realized[-1]["net_pnl_cny"] = str(_money(realized[-1]["net_pnl_cny"]) + pnl - rounded)
        arm_values[arm] = {
            "shares": arm_shares,
            "net_pnl_cny": str(pnl),
            "realized_pnl_slices": realized,
            "cash_left_unallocated_cny": str(
                ((entry * Decimal(filled - arm_shares)) + buy_fee * (Decimal(1) - ratio))
                .quantize(Decimal("0.01"))
            ),
        }
    baseline = _money(arm_values["A"]["net_pnl_cny"])
    for arm in ARMS:
        pnl = _money(arm_values[arm]["net_pnl_cny"])
        arm_values[arm]["avoided_loss_cny"] = str(max(pnl - baseline, Decimal(0)))
        arm_values[arm]["missed_profit_cny"] = str(max(baseline - pnl, Decimal(0)))
    return {
        "event_id": event["event_id"], "day": event["day"], "exit_day": event["exit_day"],
        "code": event["code"], "signal_status": event["signal"]["status"],
        "signal_admitted": admitted, "signal_gaps": gaps,
        "fee_basis": event["fee_basis"], "arms": arm_values,
    }


def _max_drawdown(series: list[Decimal]) -> Decimal:
    if not series:
        return Decimal(0)
    peak = series[0]
    result = Decimal(0)
    for value in series:
        peak = max(peak, value)
        if peak > 0:
            result = max(result, (peak - value) / peak)
    return result


def evaluate(manifest: dict[str, Any]) -> dict[str, Any]:
    if manifest.get("schema_version") != SCHEMA or manifest.get("authority") != 0:
        raise ValueError("KOL_RISK_SHADOW_MANIFEST_INVALID")
    unsigned = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    if manifest.get("manifest_sha256") != sha256(canonical(unsigned)):
        raise ValueError("KOL_RISK_SHADOW_MANIFEST_HASH_INVALID")
    scope = manifest.get("scope")
    if scope not in {"formal_continuous", "prospective_daily_shadow", "historical_baseline", "historical_sensitivity"}:
        raise ValueError("KOL_RISK_SHADOW_SCOPE_INVALID")
    coverage_days = manifest.get("coverage_days")
    coverage_records = manifest.get("coverage_records")
    events = manifest.get("events")
    if (not isinstance(coverage_days, list) or not isinstance(coverage_records, list)
            or not isinstance(events, list)):
        raise ValueError("KOL_RISK_SHADOW_MANIFEST_INVALID")
    if [row.get("day") for row in coverage_records] != coverage_days:
        raise ValueError("KOL_RISK_SHADOW_COVERAGE_RECORDS_INVALID")
    initial = _money(manifest.get("initial_equity_cny"))
    if initial <= 0:
        raise ValueError("KOL_RISK_SHADOW_INITIAL_EQUITY_INVALID")
    initial_source = manifest.get("initial_equity_source")
    if initial_source is not None:
        if not isinstance(initial_source, dict) or set(initial_source) != {"request_ref", "run_ref"}:
            raise ValueError("KOL_RISK_SHADOW_INITIAL_EQUITY_SOURCE_INVALID")
        request = json.loads(_read_ref(initial_source["request_ref"]))
        _read_ref(initial_source["run_ref"])
        if _money((request.get("account_facts") or {}).get("settled_nav")) != initial:
            raise ValueError("KOL_RISK_SHADOW_INITIAL_EQUITY_SOURCE_INVALID")
    coverage_gaps: set[str] = set()
    for row in coverage_records:
        if not isinstance(row, dict):
            raise ValueError("KOL_RISK_SHADOW_COVERAGE_RECORDS_INVALID")
        gaps = row.get("gaps", [])
        if not isinstance(gaps, list) or any(not isinstance(item, str) for item in gaps):
            raise ValueError("KOL_RISK_SHADOW_COVERAGE_RECORDS_INVALID")
        coverage_gaps.update(gaps)
    event_results = [_event_result(event) for event in events]
    event_results.sort(key=lambda item: (item["exit_day"], item["event_id"]))
    event_ids = [item["event_id"] for item in event_results]
    if len(event_ids) != len(set(event_ids)):
        raise ValueError("KOL_RISK_SHADOW_DUPLICATE_EVENT_ID")
    ledgers: dict[str, list[dict[str, Any]]] = {arm: [] for arm in ARMS}
    summaries: dict[str, dict[str, Any]] = {}
    for arm in ARMS:
        equity = initial
        daily_pnl: dict[str, Decimal] = {}
        avoided = missed = Decimal(0)
        for item in event_results:
            values = item["arms"][arm]
            pnl = _money(values["net_pnl_cny"])
            for realized in values["realized_pnl_slices"]:
                exit_day = realized["exit_day"]
                daily_pnl[exit_day] = (daily_pnl.get(exit_day, Decimal(0))
                                       + _money(realized["net_pnl_cny"]))
            avoided += _money(values["avoided_loss_cny"])
            missed += _money(values["missed_profit_cny"])
            ledgers[arm].append({
                "event_id": item["event_id"], "day": item["day"], "exit_day": item["exit_day"],
                "code": item["code"], "shares": values["shares"],
                "net_pnl_cny": values["net_pnl_cny"],
                "signal_status": item["signal_status"], "signal_admitted": item["signal_admitted"],
            })
        curve = [initial]
        daily_marks = []
        for day in sorted(daily_pnl):
            equity += daily_pnl[day]
            curve.append(equity)
            daily_marks.append({"day": day, "net_pnl_cny": str(daily_pnl[day]),
                                "equity_cny": str(equity)})
        measured = bool(event_results)
        summaries[arm] = {
            "ending_equity_cny": str(equity),
            "cumulative_return_pct": (str(((equity / initial - 1) * 100).quantize(
                Decimal("0.000001"))) if measured else None),
            "max_drawdown_pct": (str((_max_drawdown(curve) * 100).quantize(
                Decimal("0.000001"))) if measured else None),
            "avoided_loss_cny": str(avoided) if measured else None,
            "missed_profit_cny": str(missed) if measured else None,
            "daily_closed_lot_marks": daily_marks,
            "valuation_basis": "closed_lots_aggregated_by_exit_day",
            "measurement_status": ("evaluated_closed_lots" if measured
                                   else "not_evaluated_no_closed_lot"),
        }
    report = {
        "schema_version": REPORT_SCHEMA, "authority": 0,
        "experiment_id": manifest.get("experiment_id"), "scope": scope,
        "manifest_sha256": manifest["manifest_sha256"],
        "coverage_days": coverage_days, "coverage_records": coverage_records,
        "event_count": len(event_results),
        "admitted_event_count": sum(item["signal_admitted"] for item in event_results),
        "fee_statuses": sorted({item["fee_basis"] for item in event_results}),
        "events": event_results, "ledgers": ledgers, "summary": summaries,
        "constraints": {
            "production_mutations": 0, "orders": 0, "notifications": 0,
            "replacement_buys": 0, "future_information_in_signal": False,
            "remaining_cash_reallocated": False,
        },
        "coverage_gaps": sorted(coverage_gaps | {
            gap for item in event_results for gap in item["signal_gaps"]
        }),
    }
    report["report_sha256"] = sha256(canonical(report))
    return report


def write_once(path: Path, value: dict[str, Any]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = canonical(value) + b"\n"
    if target.exists():
        if target.is_symlink() or target.read_bytes() != raw:
            raise ValueError("KOL_RISK_SHADOW_OUTPUT_CONFLICT")
        return target
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with temporary.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    return target
