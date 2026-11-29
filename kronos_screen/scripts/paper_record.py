"""Record the day's mode-qualified ★E picks as Book-B paper positions so
live_monitor.py can track them under the v5 rule. Idempotent per (date, code).

Book B (user decision 2026-10-26): charge the verified first-minute HIGH as
conservative cost, deliberately without a VWAP/limit/basket discount. See
Operating Contract §5 and paper_entry_cost.py for the rationale and evidence
requirements. Existing eligibility gates still apply; this cost is not an APP
order price or execution claim. Book A shares B's cost. Book T retains its
separate legacy VWAP/limit/retry model. Historical ledger rows stay unchanged.
Reads the dated immutable Book-B freeze when available (legacy variants still
read signal_snapshots.jsonl); updates output/live/positions.jsonl.
"""
from __future__ import annotations
import argparse, json
import hashlib
import math
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from xiaocao.api.client import XiaocaoClient  # noqa: E402
from xiaocao.kol.publication import canonical_sha256  # noqa: E402
from xiaocao.live import accounts, intelligence_policy, kol_policy  # noqa: E402
from xiaocao.live import paper_decision_support as paper_support  # noqa: E402
from xiaocao.live.book_b_workflow import adjudicate_book_b, eligible_buy_rows  # noqa: E402
from xiaocao.research.shortline_comparison import record_selection_experiments  # noqa: E402
from xiaocao.live.book_b_pricing import initial_limit_price  # noqa: E402
from xiaocao.live.buy_guards import evaluate_buy_market_guard  # noqa: E402
from xiaocao.live.paper_entry_cost import CONSERVATIVE_COST_BASIS, verified_first_minute_high  # noqa: E402
from xiaocao.live.instrument_contract import (  # noqa: E402
    InstrumentContract,
    InstrumentContractError,
    PROPRIETARY_SOURCES,
    contract_from_record,
    contract_record_fields,
    entry_fee_for,
    exit_fee_for,
    has_explicit_instrument_contract,
    market_contract_verified,
    minute_trade_price,
    shares_for_budget,
    is_sellable,
    validate_market_data,
)
from xiaocao.strategy.params import (  # noqa: E402
    TREND_BUDGET_RATIO,
    TREND_REBALANCE_R,
    TREND_TOP_M,
    TREND_TRAIL_DD,
)
from xiaocao.strategy.mode_switch import (  # noqa: E402
    ACTIVE,
    PROVISIONAL,
    plan_board_lot_orders,
    select_executable_candidates,
)
from xiaocao.strategy.kol_reference import (  # noqa: E402
    DEFAULT_KOL_PUBLICATION_LEDGER,
    load_current_macheng_reference,
)
from xiaocao.strategy.trend_rules import (  # noqa: E402
    TREND_EXIT_POSTURE_MISMATCH,
    TREND_EXIT_REBALANCE,
    TREND_SWITCH_EXECUTION_EXIT,
    TREND_SWITCH_EXECUTION_REPLACEMENT,
    TREND_SWITCH_POLICY_HELD,
    classify_trend_alignment,
    generate_trend_picks,
)
from quality_governor import annotate_quality_governor, ensure_quality_fields  # noqa: E402

SNAP = Path("output/live/signal_snapshots.jsonl")
POS = Path("output/live/positions.jsonl")
ACCOUNT = Path("output/live/paper_account.json")
ACCOUNT_A = Path("output/live/paper_account_A.json")
ACCOUNT_T = Path("output/live/paper_account_T.json")
TRADES = Path("output/live/paper_trades.jsonl")
BOOK_T_CONTROL_RECEIPT = "output/live/book_t_v1_control_receipt_{date}.json"
SKIPS = Path("output/live/paper_skips.jsonl")
QUALITY_AUDIT = Path("output/live/quality_governor_audit.jsonl")
DEFAULT_STARTING_CAPITAL = 100000.0
DEFAULT_FEE_RATE = 0.0001
DEFAULT_DEPLOY_RATIO = 0.5
PAPER_RESERVE_LIMIT = 8
DEFAULT_MAX_TOTAL_EXPOSURE_RATIO = 1.0
DEFAULT_TREND_MAX_EXPOSURE_RATIO = 1.0
A_SHARE_TZ = ZoneInfo("Asia/Shanghai")

KOL_REFERENCE_FIELDS = (
    "kol_reference_status",
    "kol_reference_source",
    "kol_reference_authority",
    "kol_reference_match",
    "kol_reference_matches",
    "kol_reference_member_ids",
    "kol_reference_members",
    "kol_reference_viewpoint_id",
    "kol_reference_report_id",
    "kol_reference_source_published_at",
    "kol_reference_evaluated_at",
    "kol_reference_rank_effect",
    "kol_reference_eligibility_effect",
    "kol_reference_base_rank",
    "kol_reference_shadow_rank",
)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _paper_support_context(account: dict, positions: list[dict], client=None, *, policy_fence=None) -> tuple[dict, dict]:
    try:
        has_open_b = any(isinstance(row, dict) and row.get("book") == "B"
                         and row.get("exit_date") is None and row.get("exit_price") is None
                         for row in positions)
        marks = paper_support.fetch_paper_marks(client or (XiaocaoClient() if has_open_b else None), positions)
    except (ValueError, TypeError):
        marks = {}
    now = datetime.now(A_SHARE_TZ)
    risk = paper_support.evaluate_paper_risk(
        ROOT, account, positions, now=now, mark_provider=lambda code: marks.get(code, {}),
    )
    decision = kol_policy.load_decision(ROOT / "output/live/kol_policy/decisions", book="B", runtime="paper", now=now, **(policy_fence or {}))
    return risk, decision


def _paper_support_claim(a, risk: dict, decision: dict, baseline: list[dict],
                         slots: list[dict], *, reason: str, snapshot_sha256: str,
                         strategy_adjudication: dict | None = None,
                         experiment_capture: dict | None = None) -> dict:
    return paper_support.write_consumption(ROOT, a.date, a.pick, {
        "status": "claimed" if any(row["final_shares"] for row in slots) else "no_buy",
        "reason": reason, "snapshot_sha256": snapshot_sha256,
        "risk_receipt": risk, "kol_decision": decision,
        "supporting_health": "ok" if decision["status"] == "validated" else "degraded",
        "baseline_codes": [row["code"] for row in baseline], "slots": slots,
        "strategy_adjudication": strategy_adjudication,
        "experiment_capture": experiment_capture,
        "entry_source_failures": getattr(a, "_entry_source_failures", []),
    })


# Account/position I/O is the shared real-money SSOT in xiaocao.live.accounts
# (also used by live_monitor); these thin wrappers bind it to this script's paths.
def _load_account(initial_capital: float, fee_rate: float, path: Path = ACCOUNT) -> dict:
    return accounts.load_account(path, initial_capital, fee_rate)


def _save_account(account: dict, path: Path = ACCOUNT) -> None:
    accounts.save_account(account, path)


def _append_trade(record: dict) -> None:
    accounts.append_trade(record, TRADES)


def _append_skip(record: dict) -> None:
    SKIPS.parent.mkdir(parents=True, exist_ok=True)
    with SKIPS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _append_quality_audit(records: list[dict]) -> None:
    if not records:
        return
    if all(str(r.get("quality_governor_mode") or "off") == "off" for r in records):
        return
    QUALITY_AUDIT.parent.mkdir(parents=True, exist_ok=True)
    with QUALITY_AUDIT.open("a", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _jsonl_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _book_t_daily_semantics(date_iso: str) -> dict:
    """Read back the exact v1 T actions/fills observed for one date.

    The cumulative artifact hashes remain useful for recovery, but they are
    not sufficient evidence for a shadow comparison.  This projection binds
    the dated T trades, skips, and position transitions to the receipt without
    changing the formal ledger writer.
    """

    positions = _jsonl_rows(POS)
    trades = [
        row
        for row in _jsonl_rows(TRADES)
        if str(row.get("date") or row.get("trade_date") or "")[:10] == date_iso
        and str(row.get("book") or "") == "T"
    ]
    skips = [
        row
        for row in _jsonl_rows(SKIPS)
        if str(row.get("date") or row.get("trade_date") or "")[:10] == date_iso
        and str(row.get("book") or "") in {"", "T"}
        and str(row.get("source") or "").endswith("trend_book")
    ]
    transitions = [
        row
        for row in positions
        if str(row.get("book") or "") == "T"
        and date_iso in {
            str(row.get("entry_date") or "")[:10],
            str(row.get("exit_date") or "")[:10],
        }
    ]

    def event(row: dict, kind: str) -> dict:
        return {
            "kind": kind,
            "event_sha256": canonical_sha256(row),
            "code": row.get("code"),
            "side": row.get("side"),
            "status": row.get("status") or row.get("reason"),
            "price": row.get("price") or row.get("entry_price") or row.get("exit_price"),
            "shares": row.get("shares"),
            "notional": row.get("gross_notional") or row.get("entry_cash_out"),
            "fee": row.get("fee") or row.get("entry_fee"),
            "reason": row.get("reason") or row.get("exit_reason"),
        }

    all_actions = [event(row, "trade") for row in trades]
    all_actions.extend(event(row, "skip") for row in skips)
    all_actions.extend(event(row, "position_transition") for row in transitions)
    all_actions.sort(key=lambda row: (str(row.get("code") or ""), str(row.get("kind") or ""), str(row.get("event_sha256") or "")))
    buy_codes = sorted(
        {
            str(row.get("code"))
            for row in trades
            if str(row.get("side") or "").upper() == "BUY" and row.get("code")
        }
        | {str(row.get("code")) for row in skips if row.get("code")}
    )
    return {
        "as_of": date_iso,
        "book": "T",
        "selection": {
            "as_of": date_iso,
            "selected_codes": buy_codes,
            "actions": [
                row
                for row in all_actions
                if row.get("kind") in {"trade", "skip"}
                and (row.get("side") or "BUY").upper() == "BUY"
            ],
        },
        "actions": all_actions,
        "trade_count": len(trades),
        "skip_count": len(skips),
        "position_transition_count": len(transitions),
    }


def _write_book_t_control_receipt(
    date_iso: str,
    *,
    daily_semantics: dict | None = None,
) -> Path:
    """Snapshot the successful v1 T artifacts for an optional shadow consumer."""

    paths = {
        "positions": "output/live/positions.jsonl",
        "account": "output/live/paper_account_T.json",
        "trades": "output/live/paper_trades.jsonl",
    }
    hashes: dict[str, str] = {}
    snapshots: dict[str, str] = {}
    for name, relative_path in paths.items():
        path = ROOT / relative_path
        if not path.exists():
            if name == "trades":
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            else:
                raise FileNotFoundError(path)
        from xiaocao.utils.atomic_files import atomic_write
        raw = path.read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
        archived = ROOT / "output/live/book_t_v1_control_artifacts" / date_iso / (hashes[name] + path.suffix)
        atomic_write(archived, raw, immutable=True)
        snapshots[name] = str(archived.relative_to(ROOT))
    body = {
        "consumer": "book_t_v1_control",
        "producer": "kronos_screen/scripts/paper_record.py",
        "mode": "trend-only",
        "book": "T",
        "as_of": date_iso,
        "artifact_paths": paths,
        "artifact_hashes": hashes,
        "artifact_snapshots": snapshots,
        "writer_identity": {"automation_id": os.environ.get("CODEX_AUTOMATION_ID"),
            "thread_id": os.environ.get("CODEX_THREAD_ID"),
            "run_id": os.environ.get("XIAOCAO_DAILY_RUN_ID")},
    }
    semantics = daily_semantics or _book_t_daily_semantics(date_iso)
    if str(semantics.get("as_of") or "")[:10] != date_iso:
        raise ValueError("daily semantics date does not match control receipt")
    body["daily_semantics"] = semantics
    body["daily_semantics_sha256"] = canonical_sha256(semantics)
    receipt = {**body, "receipt_sha256": canonical_sha256(body)}
    path = ROOT / BOOK_T_CONTROL_RECEIPT.format(date=date_iso)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def _kol_reference_fields(record: dict) -> dict:
    return {field: record.get(field) for field in KOL_REFERENCE_FIELDS}


def _num(value: object) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_hhmm(value: str) -> tuple[int, int]:
    text = str(value).strip().replace(":", "")
    if len(text) < 4 or not text[:4].isdigit():
        raise ValueError(f"invalid HHMM time: {value!r}")
    hour = int(text[:2])
    minute = int(text[2:4])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid HHMM time: {value!r}")
    return hour, minute


def _validate_fill_window(start_hhmm: str, end_hhmm: str) -> None:
    if _minute_key(end_hhmm) < _minute_key(start_hhmm):
        raise ValueError("--fill-window-end must be >= --fill-window-start")


def _minute_key(value: object) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return digits[:4]


def _wait_until_fill_window_complete(date_iso: str, end_hhmm: str, settle_seconds: int) -> None:
    today = datetime.now(A_SHARE_TZ).date().isoformat()
    if date_iso != today:
        return
    hour, minute = _parse_hhmm(end_hhmm)
    target = datetime.fromisoformat(date_iso).replace(
        hour=hour, minute=minute, second=0, microsecond=0, tzinfo=A_SHARE_TZ
    )
    target = target + timedelta(minutes=1, seconds=max(0, settle_seconds))
    now = datetime.now(A_SHARE_TZ)
    if now < target:
        wait_seconds = (target - now).total_seconds()
        print(
            f"{date_iso}: waiting {wait_seconds:.0f}s for opening fill window "
            f"through {end_hhmm} to settle"
        )
        time.sleep(wait_seconds)


def _fill_window_stats(
    client: XiaocaoClient,
    code: str,
    date_iso: str,
    *,
    start_hhmm: str,
    end_hhmm: str,
    instrument_contract: dict | InstrumentContract | None = None,
) -> dict | None:
    """Legacy window statistics plus raw bars for independent cost validation.

    Legacy extrema may fall back to trade points; Paper-B conservative cost
    must use verified_first_minute_high instead of trusting these statistics.
    """
    try:
        rows = client.minute_line(
            code,
            "1min",
            "bfq",
            trade_date=date_iso.replace("-", ""),
            count=241,
        )
    except Exception:
        return None
    if not isinstance(rows, list):
        return None
    instrument_type = "equity"
    if instrument_contract is not None:
        try:
            contract = (
                instrument_contract
                if isinstance(instrument_contract, InstrumentContract)
                else contract_from_record(instrument_contract, strict=True)
            )
            assert contract is not None
            instrument_type = contract.instrument_type
        except InstrumentContractError:
            return None
    start_key = _minute_key(start_hhmm)
    end_key = _minute_key(end_hhmm)
    amt = vol = 0.0
    closes: list[float] = []
    matching_rows: list[dict] = []
    lo: float | None = None
    hi: float | None = None
    last_time: str | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        trade_time = _minute_key(row.get("tradeTime"))
        if not trade_time or trade_time < start_key or trade_time > end_key:
            continue
        c = minute_trade_price(row, instrument_type=instrument_type)
        h = _num(row.get("high")) or c
        l = _num(row.get("low")) or c
        if not c or c <= 0:
            continue
        matching_rows.append({**row, "code": row.get("code") or code})
        closes.append(c)
        if h and h > 0:
            hi = h if hi is None else max(hi, h)
        if l and l > 0:
            lo = l if lo is None else min(lo, l)
        a, v = _num(row.get("amt")), _num(row.get("vol"))
        if a and v and a > 0 and v > 0:
            amt += a
            vol += v
        last_time = trade_time
    if not closes:
        return None
    vwap = amt / vol if vol > 0 else sum(closes) / len(closes)
    return {
        "vwap": vwap,
        "low": lo,
        "high": hi,
        "last": closes[-1],
        "time": last_time,
        # Keep the exact rows used to calculate the fill attached to the
        # window.  ETF validation must never validate a detached candidate
        # fact while pricing a different set of bars.
        "code": code,
        "trade_date": date_iso,
        "source": "xiaocao_api",
        "minute_rows": matching_rows,
        "raw_minute_rows": rows,
    }


def _market_date(value: object) -> str:
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text[:10]


def _validate_etf_market_facts(
    record: dict,
    window: dict | None,
    contract: InstrumentContract,
) -> tuple[str | None, dict]:
    """Validate current facts plus the exact minute rows used by a fill."""
    if contract.instrument_type != "etf":
        return None, {}
    facts = record.get("market_data_facts")
    if not isinstance(facts, dict):
        return "MARKET_DATA_FACTS_MISSING", {
            "message": "ETF execution requires current proprietary market facts",
        }
    window_date = _market_date((window or {}).get("trade_date"))
    facts_date = _market_date(facts.get("as_of") or facts.get("trade_date"))
    if not window_date or not facts_date:
        return "MARKET_DATA_DATE_MISSING", {
            "message": "ETF market facts and fill bars must carry a trade date",
        }
    if window_date != facts_date:
        return "MARKET_DATA_DATE_MISMATCH", {
            "window_date": window_date,
            "facts_date": facts_date,
        }
    facts_code = str(facts.get("code") or "").strip().upper()
    if not facts_code:
        return "MARKET_DATA_CODE_MISSING", {
            "message": "ETF market facts must be bound to the instrument code",
        }
    if facts_code.split(".", 1)[0] != contract.code.upper().split(".", 1)[0]:
        return "MARKET_DATA_CODE_MISMATCH", {
            "facts_code": facts_code,
            "contract_code": contract.code,
        }
    source = str(facts.get("source") or "").strip().lower()
    validation = validate_market_data(
        record,
        realtime=facts.get("realtime"),
        minute_rows=(window or {}).get("minute_rows"),
        daily_rows=facts.get("daily_rows"),
        liquidity=facts.get("liquidity"),
        as_of=window_date,
        source=source,
    )
    if not validation.ok:
        return validation.reason, dict(validation.details)
    return None, {
        "market_data_source": validation.source,
        "market_data_trade_date": window_date,
    }


def _fill_price_from_window(
    record: dict,
    *,
    window: dict | None,
    limit_premium_pct: float,
    market_guard_now: datetime | None = None,
) -> tuple[float | None, str, str | None, dict]:
    """Legacy model: T cost and B eligibility only, never B conservative cost.

    First submit a limit order at L = min(open x (1+premium), basket).
    - window low <= L -> fill at min(window VWAP, L) (limit fills at L or better).
    - window low > L  -> initial limit did not fill / may be blocked. Check the
      latest window price as a real-time retry proxy; if it is still <= basket,
      buy at that real-time price, otherwise SKIP.
    - no window data  -> fall back to L anchored on open (never the basket cap).
    basket remains only the abandon bound, NOT the fill assumption."""
    basket_px = _num(record.get("basket_price"))
    open_px = _num(record.get("open"))
    metadata: dict[str, object] = {}
    if has_explicit_instrument_contract(record):
        try:
            contract = contract_from_record(record, strict=True)
            assert contract is not None
            metadata["instrument_type"] = contract.instrument_type
            metadata["lot_size"] = contract.lot_size
            metadata["settlement_cycle"] = contract.settlement_cycle
            metadata["buy_fee_rate"] = contract.buy_fee_rate
            metadata["sell_fee_rate"] = contract.sell_fee_rate
            if contract.instrument_type == "etf":
                instrument_status = str(
                    record.get("instrument_status")
                    or record.get("tradability_status")
                    or ""
                ).strip().lower()
                if instrument_status and instrument_status not in {"eligible", "tradable", "active", "ok"}:
                    metadata["skip_reason"] = "INSTRUMENT_INELIGIBLE"
                    metadata["skip_detail"] = instrument_status
                    return None, "skipped_instrument_status", record.get("basket_rule"), metadata
                provenance_source = str(contract.provenance.get("source") or "").strip().lower()
                if provenance_source not in PROPRIETARY_SOURCES:
                    metadata["skip_reason"] = "PUBLIC_SOURCE_FORBIDDEN"
                    metadata["skip_detail"] = "live/paper ETF OHLCV must use the proprietary Xiaocao API"
                    return None, "skipped_public_source", record.get("basket_rule"), metadata
                if not market_contract_verified(contract):
                    metadata["skip_reason"] = "MARKET_CONTRACT_UNVERIFIED"
                    metadata["skip_detail"] = "realtime/minute/daily/fill contract must be verified"
                    return None, "skipped_market_contract", record.get("basket_rule"), metadata
                validation_reason, validation_details = _validate_etf_market_facts(
                    record,
                    window,
                    contract,
                )
                if validation_reason:
                    metadata["skip_reason"] = validation_reason
                    metadata["skip_detail"] = validation_details
                    return None, "skipped_market_data", record.get("basket_rule"), metadata
        except InstrumentContractError as exc:
            metadata["skip_reason"] = "INSTRUMENT_CONTRACT_UNVERIFIED"
            metadata["skip_detail"] = str(exc)
            return None, "skipped_instrument_contract", record.get("basket_rule"), metadata
    guard_ok, guard_reason, guard_evidence = evaluate_buy_market_guard(record, now=market_guard_now)
    metadata.update(guard_evidence)
    if not guard_ok:
        metadata["skip_reason"] = guard_reason
        metadata["skip_detail"] = "MARKET_GUARD"
        return None, "skipped_market_guard", record.get("basket_rule"), metadata
    limit_px = initial_limit_price(open_px, basket_px, premium_pct=limit_premium_pct)
    if limit_px is not None:
        metadata["fill_limit_price"] = round(limit_px, 4)
        metadata["fill_limit_premium_pct"] = limit_premium_pct
    if window:
        if window.get("high"):
            metadata["fill_window_high"] = round(float(window["high"]), 4)
        if window.get("low"):
            metadata["fill_window_low"] = round(float(window["low"]), 4)
        metadata["fill_window_vwap"] = round(float(window["vwap"]), 4)
        if window.get("last"):
            metadata["fill_window_last"] = round(float(window["last"]), 4)
        if window.get("time"):
            metadata["fill_window_time"] = window["time"]
        if limit_px is None:
            return float(window["vwap"]), "opening_window_vwap", None, metadata
        lo = _num(window.get("low"))
        if lo is not None and lo > limit_px:
            realtime_px = _num(window.get("last"))
            metadata["initial_fill_blocked"] = True
            metadata["initial_fill_block_reason"] = "LIMIT_NOT_REACHED"
            if realtime_px is not None and basket_px is not None and basket_px > 0 and realtime_px <= basket_px:
                metadata["fill_retry"] = True
                metadata["fill_retry_reason"] = "LIMIT_NOT_REACHED_REALTIME_WITHIN_BASKET"
                metadata["fill_retry_price"] = round(realtime_px, 4)
                return (
                    realtime_px,
                    "retry_realtime_after_limit_reject",
                    record.get("basket_rule"),
                    metadata,
                )
            metadata["skip_reason"] = "LIMIT_NOT_REACHED"
            if realtime_px is None:
                metadata["skip_detail"] = "NO_REALTIME_RETRY_PRICE"
            elif basket_px is None or basket_px <= 0:
                metadata["skip_detail"] = "NO_BASKET_RETRY_BOUND"
            else:
                metadata["skip_detail"] = "REALTIME_ABOVE_BASKET"
            return None, "skipped_limit_not_reached", record.get("basket_rule"), metadata
        return (
            min(float(window["vwap"]), limit_px),
            "opening_window_vwap_capped_by_limit",
            record.get("basket_rule"),
            metadata,
        )
    if limit_px is not None:
        metadata["fill_fallback"] = "limit_no_window_data"
        return limit_px, "limit_fallback", record.get("basket_rule"), metadata
    if basket_px is not None and basket_px > 0:
        metadata["fill_fallback"] = "basket_no_window_no_open"
        return basket_px, "basket_fallback", record.get("basket_rule"), metadata
    return open_px, "open_fallback", None, metadata


def _fill_price(record: dict) -> tuple[float | None, str, str | None]:
    precomputed = record.get("_paper_fill")
    if isinstance(precomputed, dict):
        return (
            _num(precomputed.get("price")),
            str(precomputed.get("basis") or "opening_window_capped_by_basket"),
            precomputed.get("basket_rule"),
        )
    basket = record.get("basket_price")
    try:
        basket_px = float(basket) if basket not in (None, "") else None
    except (TypeError, ValueError):
        basket_px = None
    if basket_px and basket_px > 0:
        return basket_px, "basket", record.get("basket_rule")
    opn = record.get("open")
    try:
        open_px = float(opn) if opn not in (None, "") else None
    except (TypeError, ValueError):
        open_px = None
    return open_px, "open", None


def _attach_fill_prices(
    client: XiaocaoClient,
    picks: list[dict],
    date_iso: str,
    *,
    start_hhmm: str,
    end_hhmm: str,
    limit_premium_pct: float,
    conservative_entry: bool = False,
    opening_high_proofs: dict[str, dict] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Returns (fillable, skipped). Skipped picks (limit never reached) are
    surfaced for audit, never silently dropped."""
    out: list[dict] = []
    skipped: list[dict] = []
    for record in picks:
        code = str(record.get("code") or "")
        window = _fill_window_stats(
            client,
            code,
            date_iso,
            start_hhmm=start_hhmm,
            end_hhmm=end_hhmm,
            instrument_contract=(
                record
                if has_explicit_instrument_contract(record)
                else None
            ),
        )
        price, basis, basket_rule, metadata = _fill_price_from_window(
            record,
            window=window,
            limit_premium_pct=limit_premium_pct,
        )
        if conservative_entry:
            if window is not None and opening_high_proofs and code in opening_high_proofs:
                window["opening_high_proof"] = opening_high_proofs[code]
            # User's adverse-cost benchmark, not an execution optimisation.
            # Preserve eligibility; never lower verified HIGH to VWAP or a cap.
            high, evidence = verified_first_minute_high(
                window, code=code, trade_date=date_iso,
                start_hhmm=start_hhmm, end_hhmm=end_hhmm,
                observed_at=datetime.now(A_SHARE_TZ),
            )
            metadata["fill_cost_evidence"] = evidence
            metadata["fill_eligibility_basis"] = basis
            if metadata.get("skip_reason"):
                metadata["fill_eligibility_rejection"] = {
                    "reason": metadata["skip_reason"],
                    "detail": metadata.get("skip_detail"),
                }
            if high is None:
                price, basis = None, "skipped_unproven_first_minute_high"
                metadata["skip_reason"] = "FIRST_MINUTE_HIGH_UNPROVEN"
                metadata["skip_detail"] = evidence["reason"]
            elif price is not None:
                price, basis = high, CONSERVATIVE_COST_BASIS
                metadata["fill_window_high"] = high
        enriched = dict(record)
        enriched["_paper_fill"] = {
            "price": price,
            "basis": basis,
            "basket_rule": basket_rule,
            **metadata,
        }
        if price is None and metadata.get("skip_reason"):
            skipped.append(enriched)
        else:
            out.append(enriched)
    return out, skipped


def _board_lot_cost(price: float, fee_rate: float, lot_size: int = 100) -> float:
    gross_notional = float(lot_size) * price
    entry_fee = round(gross_notional * fee_rate, 2)
    return round(gross_notional + entry_fee, 2)


def _entry_lot_cost(record: dict, price: float, fallback_fee_rate: float) -> float | None:
    """Return one executable lot cost, with ETF metadata taking precedence."""
    if has_explicit_instrument_contract(record):
        try:
            contract = contract_from_record(record, strict=True)
        except InstrumentContractError:
            return None
        assert contract is not None
        gross_notional = float(contract.lot_size) * price
        return round(gross_notional + entry_fee_for(contract, gross_notional), 2)
    return _board_lot_cost(price, fallback_fee_rate)


def _filter_affordable_equal_weight(
    picks: list[dict],
    deployable_cash: float,
    cash: float,
    fee_rate: float,
) -> tuple[list[dict], float]:
    remaining = list(picks)
    while remaining:
        target_notional = deployable_cash / len(remaining)
        filtered: list[dict] = []
        for record in remaining:
            px, _, _ = _fill_price(record)
            if not px:
                continue
            min_lot_cost = _entry_lot_cost(record, float(px), fee_rate)
            if min_lot_cost is not None and min_lot_cost <= min(target_notional, cash):
                filtered.append(record)
        if len(filtered) == len(remaining):
            return filtered, target_notional
        remaining = filtered
    return [], 0.0


def _filter_affordable_fixed_slot(
    picks: list[dict],
    target_notional: float,
    cash: float,
    fee_rate: float,
) -> list[dict]:
    """Affordability check for quality-governor ON.

    The target_notional is derived from the original slot count. We do not
    reallocate cash from filtered weak slots into the remaining names.
    """
    out: list[dict] = []
    for record in picks:
        px, _, _ = _fill_price(record)
        if not px:
            continue
        min_lot_cost = _entry_lot_cost(record, float(px), fee_rate)
        if min_lot_cost is not None and min_lot_cost <= min(target_notional, cash):
            out.append(record)
    return out


def _quality_governor_buyable(
    picks: list[dict],
    mode: str,
) -> tuple[list[dict], list[dict], int]:
    annotated = [annotate_quality_governor(p, mode) for p in picks]
    slot_count = len(annotated)
    if mode == "on":
        active = [p for p in annotated if float(p.get("quality_slot_weight") or 0.0) > 0.0]
    else:
        active = list(annotated)
    return annotated, active, slot_count


def _quality_audit_records(
    *,
    date_iso: str,
    pick: str,
    mode: str,
    candidates: list[dict],
    actual_buy_codes: set[str],
    slot_count: int,
    deployable_cash: float,
    target_notional: float,
) -> list[dict]:
    rows: list[dict] = []
    for r in candidates:
        code = str(r.get("code") or "")
        rows.append({
            "ts": _now_iso(),
            "date": date_iso,
            "source": f"auto:{pick}",
            "quality_governor_mode": mode,
            "code": code,
            "name": r.get("name"),
            "mode": r.get("mode"),
            "primary_score": r.get("primary_score"),
            "primary_score_label": r.get("primary_score_label"),
            "p_score": r.get("p_score"),
            "quality_tag": r.get("quality_tag"),
            "shadow_action": r.get("quality_governor_action"),
            "shadow_reason": r.get("quality_governor_reason"),
            "quality_slot_weight": r.get("quality_slot_weight"),
            "actual_action": "BUY" if code in actual_buy_codes else "CASH_SLOT",
            "slot_count": slot_count,
            "deployable_cash": round(deployable_cash, 2),
            "target_notional": round(target_notional, 2),
            "slot_cash_sizing": True,
            "no_reallocation_from_filtered_slots": mode == "on",
        })
    return rows


def _intelligence_config_from_args(a) -> intelligence_policy.IntelligenceTradeConfig:
    return intelligence_policy.IntelligenceTradeConfig(
        mode=str(getattr(a, "intelligence_trade", "shadow") or "shadow"),
        buy_threshold=float(getattr(a, "ai_buy_threshold", 0.2)),
        score_bonus=float(getattr(a, "ai_score_bonus", 20.0)),
        veto_min_confidence=float(getattr(a, "ai_veto_confidence", 0.7)),
    )


def _select_intelligence_picks(
    day_live: list[dict],
    *,
    pick: str,
    config: intelligence_policy.IntelligenceTradeConfig,
    asof: str | None = None,
) -> intelligence_policy.BuySelection:
    rows = [ensure_quality_fields(r) for r in day_live]
    if pick == "mode_exec_star":
        # Mode authority is upstream of every auxiliary/AI layer.  Restrict AI
        # review to already selected executable picks so it may remove risk but
        # cannot restore a COLD/UNKNOWN mode or a BJSE name.
        rows = [
            row for row in rows
            if row.get("mode_exec_star")
            and row.get("mode_trade_eligible")
            and not str(row.get("code") or "").endswith(".BJSE")
        ]
    return intelligence_policy.select_buy_candidates(rows, pick_col=pick, config=config, asof=asof)


def _candidate_rank(row: dict) -> tuple:
    return (int(_num(row.get("mode_exec_candidate_rank")) or 9999),
            -float(_num(row.get("mode_exec_score")) or 0.0), str(row.get("code") or ""))


def _price_priority(row: dict) -> tuple:
    selected = row.get("mode_exec_star") is True
    return (not selected, int(_num(row.get("mode_exec_rank")) or 9999) if selected else 0)


def _mode_exec_candidate_pool(day_live: list[dict], limit: int = PAPER_RESERVE_LIMIT) -> list[dict]:
    rows = [
        ensure_quality_fields(row) for row in day_live
        if row.get("mode_trade_eligible")
        and row.get("mode_state") in {ACTIVE, PROVISIONAL}
        and not str(row.get("code") or "").endswith(".BJSE")
        and row.get("executable_fillable", True) is True
    ]
    rows.sort(key=_candidate_rank)
    reserve_count = max(0, limit)
    # Keep every eligible adjudicated seat, including modes first represented
    # below the reserve cutoff. Allocation still uses the original rank order.
    return rows[:reserve_count] + eligible_buy_rows(rows[reserve_count:])


def _opening_high_plan(day_live: list[dict]) -> dict[str, list[str]]:
    pool = _mode_exec_candidate_pool(day_live)
    priority = list(dict.fromkeys(row["code"] for row in sorted(eligible_buy_rows(pool), key=_price_priority)))
    reserves = list(dict.fromkeys(row["code"] for row in pool[:PAPER_RESERVE_LIMIT]))
    return {"priority_codes": priority, "reserve_codes": reserves,
            "capture_codes": list(dict.fromkeys([*priority, *reserves]))}


def _audit_intelligence_vetoes(
    *,
    date_iso: str,
    pick: str,
    selection: intelligence_policy.BuySelection,
) -> None:
    if selection.mode != "on":
        return
    for r in selection.vetoed:
        event_types = r.get("ai_hard_veto_event_types") or []
        reason = r.get("ai_hard_veto_reason") or "AI hard-veto event"
        print(
            f"{date_iso}: SKIP {r.get('code')} {r.get('name')} — "
            f"AI_HARD_VETO ({','.join(event_types) or 'unknown'}; {reason})"
        )
        _append_skip({
            "ts": _now_iso(),
            "date": date_iso,
            "code": r.get("code"),
            "name": r.get("name"),
            "source": f"auto:{pick}",
            "reason": "AI_HARD_VETO",
            "detail": reason,
            "event_types": event_types,
            "veto_flags": r.get("ai_hard_veto_flags") or [],
            "ai_intelligence_short_score": r.get("ai_intelligence_short_score"),
            "ai_intelligence_trade_score": r.get("ai_intelligence_trade_score"),
            "ai_intelligence_trade_mode": selection.mode,
        })


def _parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--morning-freeze-receipt", type=Path)
    ap.add_argument("--kol-review-receipt", type=Path)
    ap.add_argument("--allow-legacy-snapshots", action="store_true",
                    help="explicit isolated experiment only; forbidden in formal morning automation")
    ap.add_argument(
        "--pick",
        choices=["mode_exec_star", "vb_star", "kp_star", "mode_star"],
        default="mode_exec_star",
                    help="which variant to paper-trade "
                         "(mode_exec_star=★E shared mode switch; other variants are baselines)")
    ap.add_argument("--initial-capital", type=float, default=DEFAULT_STARTING_CAPITAL,
                    help="initial paper account cash; only used when the account file does not exist")
    ap.add_argument("--fee-rate", type=float, default=DEFAULT_FEE_RATE,
                    help="one-way transaction fee rate, e.g. 0.0001 = 1bp")
    ap.add_argument("--notional", type=float, default=None,
                    help="optional max RMB per position; defaults to available cash / number of buyable picks")
    ap.add_argument("--deploy-ratio", type=float, default=DEFAULT_DEPLOY_RATIO,
                    help="daily Book-B batch cap as a fraction of settled NAV; default 0.5")
    ap.add_argument("--max-total-exposure-ratio", type=float, default=DEFAULT_MAX_TOTAL_EXPOSURE_RATIO,
                    help="cap overlapping T+1 gross exposure as a fraction of settled NAV; default 1.0")
    ap.add_argument("--profile", default="v5")
    ap.add_argument("--allow-additional", action="store_true",
                    help="allow additional auto buys for the same date after an earlier paper-record")
    ap.add_argument("--fill-window-start", default="0930",
                    help="opening execution window start, HHMM; default 0930")
    ap.add_argument("--fill-window-end", default="0931",
                    help="opening execution window end, HHMM; default 0931")
    ap.add_argument("--limit-premium-pct", type=float, default=0.5,
                    help="eligibility limit premium (%%), also used by Book T's legacy cost model; "
                         "Book B always charges verified first-minute HIGH; default 0.5")
    ap.add_argument("--fill-settle-seconds", type=int, default=5,
                    help="seconds after the next minute to wait before reading the end bar")
    ap.add_argument("--no-wait-fill-window", action="store_true",
                    help="do not wait for the opening fill window to complete")
    ap.add_argument("--no-book-a", action="store_true",
                    help="skip the book-A (validated open->next-close reference) recording")
    ap.add_argument("--quality-governor", choices=["off", "shadow", "on"], default="off",
                    help="quality governor mode: off=ignore, shadow=audit only, "
                         "on=leave weak-primary slots in cash without reallocating")
    ap.add_argument("--intelligence-trade", choices=["off", "shadow", "on"], default="shadow",
                    help="Book-B paper intelligence mode: off=base picks only, "
                         "shadow=audit only, on=agent_review short score reranks candidates "
                         "and hard-veto skips severe event-risk names")
    ap.add_argument("--ai-buy-threshold", type=float, default=0.2,
                    help="minimum agent_short_score for a non-base candidate to enter the Book-B paper ranking pool")
    ap.add_argument("--ai-score-bonus", type=float, default=20.0,
                    help="rank_score bonus multiplier for agent_short_score in Book-B paper ranking")
    ap.add_argument("--ai-veto-confidence", type=float, default=0.7,
                    help="minimum model confidence for a hard-veto event to block Book-B paper buys")
    ap.add_argument("--trend-only", action="store_true",
                    help="record Book T trend paper positions only; skips Book B/A")
    ap.add_argument("--trend-budget-ratio", type=float, default=TREND_BUDGET_RATIO,
                    help="Book T paper account initial capital as a ratio of --initial-capital")
    ap.add_argument("--trend-max-positions", type=int, default=TREND_TOP_M,
                    help="target number of Book T positions")
    ap.add_argument("--trend-max-total-exposure-ratio", type=float, default=DEFAULT_TREND_MAX_EXPOSURE_RATIO,
                    help="Book T open gross exposure cap / Book T initial capital")
    ap.add_argument(
        "--trend-kol-publication-ledger",
        default=str(DEFAULT_KOL_PUBLICATION_LEDGER),
        help=(
            "published KOL ledger used for authority-zero Book T MaChe reference telemetry; "
            "never changes eligibility/order/fills"
        ),
    )
    return ap.parse_args()


def _main_locked(a=None):
    a = a or _parse_args()
    if a.allow_legacy_snapshots and os.environ.get("CODEX_AUTOMATION_ID"):
        raise ValueError("LEGACY_SNAPSHOTS_FORBIDDEN_IN_AUTOMATION")
    _parse_hhmm(a.fill_window_start)
    _parse_hhmm(a.fill_window_end)
    _validate_fill_window(a.fill_window_start, a.fill_window_end)
    if a.trend_only:
        client = XiaocaoClient()
        _record_book_t(client, a, wait_for_fill_window=not a.no_wait_fill_window)
        try:
            receipt_path = _write_book_t_control_receipt(a.date)
            print(f"{a.date}: Book T v1 control receipt -> {receipt_path}")
        except OSError as exc:
            raise RuntimeError("BOOK_T_CONTROL_RECEIPT_FAILED_AFTER_LEDGER_WRITE") from exc
        return
    if a.pick == "mode_exec_star":
        # A consumed zero-buy batch and an interrupted claimed writer are
        # both final for automatic retries, including --allow-additional.
        prior_consumption = paper_support.read_consumption(ROOT, a.date, a.pick)
        if prior_consumption is not None:
            terminal = paper_support.read_consumption_result(ROOT, a.date, a.pick)
            status = terminal["status"] if terminal else "claimed; reconciliation_required"
            print(f"{a.date}: paper policy already consumed ({status}); no rewrite")
            return
    try:
        account = _load_account(a.initial_capital, a.fee_rate)
    except (OSError, ValueError, TypeError, AttributeError):
        if a.pick != "mode_exec_star":
            raise
        account = {}
    paper_positions = paper_support.read_paper_positions(POS)
    dated_freeze = Path(f"output/live/book_b_live_freeze_{a.date}.jsonl")
    frozen_receipt = None
    if a.pick == "mode_exec_star" and not a.allow_legacy_snapshots:
        from xiaocao.live.morning_bundle import acquire_bundle, bundle_required, has_bundle_evidence, read_consumed_rows, resolve_receipt, validate_components
        live_dir = dated_freeze.parent
        if a.morning_freeze_receipt:
            frozen_receipt = json.loads(a.morning_freeze_receipt.read_bytes())
        elif has_bundle_evidence(live_dir, a.date) or bundle_required(a.date):
            frozen_receipt = acquire_bundle(live_dir, a.date)
        else:
            # Compatibility with already published immutable historical runs;
            # a missing component is repair_required, never a mutable fallback.
            report = live_dir / f"recommend_{a.date}.md"
            queue = live_dir / f"intelligence_review_queue_{a.date}.json"
            frozen_receipt = {"status": "ready", "snapshot_path": str(dated_freeze),
                **validate_components(a.date, dated_freeze.read_bytes(), report.read_bytes(), queue.read_bytes())}
        if frozen_receipt.get("status") != "ready":
            raise ValueError("MORNING_BUNDLE_REPAIR_REQUIRED:" + str(frozen_receipt.get("reason")))
        frozen_receipt = resolve_receipt(frozen_receipt, a.date, live_dir=live_dir)
        snaps = read_consumed_rows(frozen_receipt, a.date, live_dir=live_dir)
        selection_source = Path(frozen_receipt["snapshot_path"])
        snapshot_sha256 = frozen_receipt["snapshot_raw_sha256"]
    else:
        selection_source = dated_freeze if a.pick == "mode_exec_star" and dated_freeze.exists() else SNAP
        raw = selection_source.read_bytes() if selection_source.exists() else b""
        snapshot_sha256 = hashlib.sha256(raw).hexdigest() if raw else ""
        snaps = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    if getattr(a, "_opening_high_snapshot_sha256", snapshot_sha256) != snapshot_sha256:
        raise ValueError("FIRST_MINUTE_PROOF_BATCH_MISMATCH")
    if getattr(a, "_opening_high_capture_path", None):
        captured = json.loads(a._opening_high_capture_path.read_bytes())
        digest = captured.pop("sha256")
        if digest != a._opening_high_capture_sha256 or canonical_sha256(captured) != digest:
            raise ValueError("FIRST_MINUTE_CAPTURE_HASH_MISMATCH")
        binding = captured["binding"]
        expected = {"automation_id": os.environ.get("CODEX_AUTOMATION_ID"),
                    "thread_id": os.environ.get("CODEX_THREAD_ID"),
                    "run_dir": os.environ.get("XIAOCAO_DAILY_RUN_DIR"),
                    "snapshot_raw_sha256": snapshot_sha256,
                    "checkpoint_sha256": (frozen_receipt or {}).get("checkpoint_sha256")}
        if captured.get("date") != a.date or binding != expected:
            raise ValueError("FIRST_MINUTE_CAPTURE_OWNER_MISMATCH")
        a._opening_high_proofs = captured["proofs"]

    strategy_adjudication = None
    experiment_capture = None
    policy_fence = {}

    def no_buy_support(reason: str, *, context=None, source_blocked=False) -> None:
        if a.pick != "mode_exec_star":
            return
        risk, decision = context or _paper_support_context(account, paper_positions, policy_fence=policy_fence)
        _paper_support_claim(a, risk, decision, [], [], reason=reason, snapshot_sha256=snapshot_sha256,
                             strategy_adjudication=strategy_adjudication,
                             experiment_capture=experiment_capture)
        paper_support.complete_consumption(ROOT, a.date, a.pick, entries=[], source_blocked=source_blocked)
        print(f"{a.date}: paper policy no-buy receipt: {reason}; risk={risk['status']}; KOL={decision['status']}")

    if frozen_receipt is None and not selection_source.exists():
        no_buy_support("NO_SNAPSHOTS")
        print("no snapshots; run live_recommend first"); return
    day_live = [r for r in snaps if r.get("date") == a.date and r.get("is_live")
                and r.get("book", "B") == "B"]
    if frozen_receipt is not None or selection_source == dated_freeze:
        latest_rows = day_live
    else:
        latest_capture = max((str(r.get("captured_at") or "") for r in day_live), default="")
        latest_rows = [
            r for r in day_live
            if str(r.get("captured_at") or "") == latest_capture
        ]
    intelligence_config = _intelligence_config_from_args(a)
    if latest_rows and frozen_receipt and frozen_receipt.get("checkpoint_sha256") and intelligence_config.mode != "off":
        from xiaocao.live.morning_bundle import apply_support
        try:
            latest_rows = apply_support(live_dir, a.date, frozen_receipt, latest_rows)
        except (OSError, ValueError, KeyError, TypeError):
            if intelligence_config.mode == "on":
                raise
            latest_rows = [{**r, "intelligence_support_status": "degraded_unavailable"} for r in latest_rows]
            print("supporting_health=degraded: original picks preserved; derived intelligence unavailable")
    if a.pick == "mode_exec_star":
        if selection_source == SNAP:
            # Legacy/test fallback: derive ★E only when the immutable dated
            # producer artifact is unavailable.
            latest_rows = select_executable_candidates(latest_rows, top_n=3)
        # Existing consumption.snapshot_sha256 is the raw file digest. The
        # shared explanation must use the producer's canonical digest instead.
        from xiaocao.live.trading_runner import frozen_rows_digest
        explanation_freeze = frozen_receipt or {
            "market_date": a.date, "snapshot_sha256": frozen_rows_digest(latest_rows),
            "snapshot_raw_sha256": snapshot_sha256, "snapshot_row_count": len(latest_rows),
        }
        support_receipt = _morning_support_receipt(a, explanation_freeze)
        policy_fence = kol_policy.review_publication_fence(support_receipt)
        decision_for_selection = kol_policy.load_decision(
            ROOT / "output/live/kol_policy/decisions", book="B", runtime="paper",
            now=datetime.now(A_SHARE_TZ), **policy_fence,
        )
        adjudication = adjudicate_book_b(latest_rows, decision_for_selection,
            freeze=explanation_freeze, runtime="paper", support_receipt=support_receipt)
        try:
            experiment_capture = record_selection_experiments(ROOT, a.date, snaps, adjudication.receipt)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            experiment_capture = {"status": "degraded", "reason": type(exc).__name__}
            print("supporting_health=degraded: isolated shortline experiment capture unavailable")
        latest_rows, strategy_adjudication = adjudication.rows, adjudication.receipt
    selection = _select_intelligence_picks(
        latest_rows,
        pick=a.pick,
        config=intelligence_config,
        asof=f"{a.date[:10]}T09:30:00+08:00",
    )
    _audit_intelligence_vetoes(date_iso=a.date, pick=a.pick, selection=selection)
    if a.pick == "mode_exec_star" and intelligence_config.mode != "on":
        picks = sorted(_mode_exec_candidate_pool(latest_rows), key=_price_priority)
    else:
        picks = selection.selected
    if not picks:
        no_buy_support("NO_ELIGIBLE_STAR_E")
        print(f"{a.date}: no live {a.pick} picks to paper-record (is_live snapshot required)"); return
    if a.pick == "mode_exec_star" and any(
        isinstance(account.get(key), bool) or not isinstance(account.get(key), (int, float))
        or not math.isfinite(account[key]) for key in ("initial_capital", "cash", "fee_rate", "realized_pnl")
    ):
        no_buy_support("PAPER_ACCOUNT_INVALID")
        return
    fee_rate = float(account.get("fee_rate", a.fee_rate))
    existing = set()
    open_codes = set()
    existing_auto_for_date = 0
    if POS.exists():
        for r in paper_positions:
            try:
                if r.get("book") != "B":
                    continue  # book A entries never block / get blocked by book B
                existing.add((r.get("entry_date"), r.get("code")))
                if r.get("exit_date") is None and r.get("exit_price") is None:
                    open_codes.add(r.get("code"))
                if r.get("entry_date") == a.date and r.get("source") == f"auto:{a.pick}":
                    existing_auto_for_date += 1
            except Exception:
                pass
    if existing_auto_for_date and not a.allow_additional:
        print(
            f"{a.date}: already paper-recorded {existing_auto_for_date} auto {a.pick} "
            "position(s); skip additional buys"
        )
        return
    buyable = [
        annotate_quality_governor(r, a.quality_governor) for r in picks
        if (a.date, r.get("code")) not in existing
        and r.get("code") not in open_codes
        and r.get("open")
    ]
    if not buyable:
        no_buy_support("NO_NEW_BUYABLE_STAR_E")
        print(
            f"{a.date}: no new buyable {a.pick} picks "
            f"(cash={float(account.get('cash', 0.0)):.2f})"
        )
        return
    if not a.no_wait_fill_window:
        _wait_until_fill_window_complete(a.date, a.fill_window_end, a.fill_settle_seconds)
    # Read the settled minute for the entire short list without bursting the
    # supplier. The pre/post-09:31 bracket has its own paced batch client.
    client = XiaocaoClient(minimum_request_interval=0.5) if a.pick == "mode_exec_star" else XiaocaoClient()
    buyable, skipped = _attach_fill_prices(
        client,
        buyable,
        a.date,
        start_hhmm=a.fill_window_start,
        end_hhmm=a.fill_window_end,
        limit_premium_pct=a.limit_premium_pct,
        conservative_entry=True,
        opening_high_proofs=getattr(a, "_opening_high_proofs", None),
    )
    a._entry_source_failures = [{"code": row.get("code"),
        "reason": row["_paper_fill"].get("skip_detail")} for row in skipped
        if row["_paper_fill"].get("skip_reason") == "FIRST_MINUTE_HIGH_UNPROVEN"]
    for r in skipped:
        meta = r.get("_paper_fill") or {}
        print(
            f"{a.date}: SKIP {r.get('code')} {r.get('name')} — "
            f"{meta.get('skip_reason')} (limit {meta.get('fill_limit_price')}, "
            f"window low {meta.get('fill_window_low')}, "
            f"realtime {meta.get('fill_window_last')}, "
            f"detail {meta.get('skip_detail')})"
        )
        _append_skip({
            "ts": _now_iso(), "date": a.date, "code": r.get("code"),
            "name": r.get("name"), "source": f"auto:{a.pick}",
            "reason": meta.get("skip_reason"),
            "detail": meta.get("skip_detail"),
            "fill_cost_evidence": meta.get("fill_cost_evidence"),
            "fill_eligibility_basis": meta.get("fill_eligibility_basis"),
            "fill_eligibility_rejection": meta.get("fill_eligibility_rejection"),
            "limit_price": meta.get("fill_limit_price"),
            "window_low": meta.get("fill_window_low"),
            "window_vwap": meta.get("fill_window_vwap"),
            "window_last": meta.get("fill_window_last"),
            "basket_price": r.get("basket_price"), "open": r.get("open"),
            "market_guard_required": meta.get("market_guard_required"),
            "market_guard_status": meta.get("market_guard_status"),
            "market_down_price": meta.get("down_price"),
            "market_latest_price": meta.get("latest_price"),
            "market_observed_at": meta.get("observed_at"),
            "primary_score": r.get("primary_score"),
            "p_score": r.get("p_score"),
            "quality_tag": r.get("quality_tag"),
            "quality_governor_mode": a.quality_governor,
            "intelligence_trade_mode": a.intelligence_trade,
            "ai_intelligence_short_score": r.get("ai_intelligence_short_score"),
            "ai_intelligence_trade_score": r.get("ai_intelligence_trade_score"),
            "ai_intelligence_trade_rank": r.get("ai_intelligence_trade_rank"),
            "ai_intelligence_trade_reason": r.get("ai_intelligence_trade_reason"),
            "ai_intelligence_replaced_base_pick": bool(r.get("ai_intelligence_replaced_base_pick")),
            "ai_hard_veto": bool(r.get("ai_hard_veto")),
        })
    if not buyable:
        source_blocked = any((r.get("_paper_fill") or {}).get("skip_reason") ==
                             "FIRST_MINUTE_HIGH_UNPROVEN" for r in skipped)
        no_buy_support("FIRST_MINUTE_SOURCE_BLOCKED" if source_blocked else "ALL_FILL_GUARDS_SKIPPED",
                       source_blocked=source_blocked)
        print(f"{a.date}: all {a.pick} picks skipped (entry eligibility or cost evidence unproven)")
        return
    if not a.no_book_a and a.pick != "mode_exec_star":
        _record_book_a(buyable, a, fee_rate)
    cash = float(account.get("cash", 0.0))
    deploy_ratio = float(a.deploy_ratio)
    if not (0 < deploy_ratio <= 1):
        raise SystemExit("--deploy-ratio must be in (0, 1]")
    ks_factor, ks_reason = _kill_switch_factor()
    print(f"{a.date}: kill-switch — {ks_reason} (deploy factor {ks_factor:.1f})")
    policy_context = _paper_support_context(account, paper_positions, client, policy_fence=policy_fence) if a.pick == "mode_exec_star" else None
    if policy_context and policy_context[0]["status"] == "BLOCKED":
        no_buy_support("PAPER_RISK_BLOCKED", context=policy_context)
        return
    if ks_factor <= 0 and a.pick != "mode_exec_star":
        print(f"{a.date}: book B buys PAUSED by kill-switch; data capture & book A continue")
        return
    # Select the original representable slots before narrowing. Risk/KOL
    # reductions cannot make another candidate eligible or refill a vacated slot.
    if a.pick != "mode_exec_star":
        deploy_ratio = deploy_ratio * ks_factor
    max_total_exposure_ratio = float(a.max_total_exposure_ratio)
    if not (0 < max_total_exposure_ratio <= 1):
        raise SystemExit("--max-total-exposure-ratio must be in (0, 1]")
    current_open_cost = 0.0
    for l in _load_positions_from_file(POS):
        if l.get("book") == "B" and l.get("exit_date") is None and l.get("exit_price") is None:
            current_open_cost += float(l.get("gross_notional") or 0.0)
    if policy_context and policy_context[0].get("valuation"):
        current_open_cost = max(current_open_cost, policy_context[0]["valuation"]["market_value"])
    settled_nav = max(
        0.0,
        float(account.get("initial_capital", a.initial_capital))
        + float(account.get("realized_pnl", 0.0)),
    )
    exposure_base = settled_nav if a.pick == "mode_exec_star" else float(
        account.get("initial_capital", a.initial_capital)
    )
    exposure_budget = max(0.0, exposure_base * max_total_exposure_ratio - current_open_cost)
    if a.pick == "mode_exec_star":
        # Batch budget is NAV based.  Using remaining cash * 50% would make
        # every T+1 cohort mechanically smaller than the previous one.
        deployable_cash = min(cash, settled_nav * deploy_ratio, exposure_budget)
    elif a.notional is not None:
        deployable_cash = cash
    else:
        deployable_cash = min(cash * deploy_ratio, exposure_budget)
    if deployable_cash <= 0:
        no_buy_support("EXPOSURE_BUDGET_EXHAUSTED", context=policy_context)
        print(
            f"{a.date}: exposure budget exhausted for {a.pick} "
            f"(cash={cash:.2f}, open_cost={current_open_cost:.2f}, "
            f"max_total_exposure_ratio={max_total_exposure_ratio:.0%})"
        )
        return
    quality_candidates, quality_buyable, quality_slot_count = _quality_governor_buyable(
        buyable,
        a.quality_governor,
    )
    if a.quality_governor == "on" and not quality_buyable:
        no_buy_support("QUALITY_LEFT_ALL_SLOTS_CASH", context=policy_context)
        target_notional = deployable_cash / max(quality_slot_count, 1)
        _append_quality_audit(_quality_audit_records(
            date_iso=a.date,
            pick=a.pick,
            mode=a.quality_governor,
            candidates=quality_candidates,
            actual_buy_codes=set(),
            slot_count=quality_slot_count,
            deployable_cash=deployable_cash,
            target_notional=target_notional,
        ))
        print(f"{a.date}: quality-governor ON left all {a.pick} slots in cash")
        return
    if a.pick == "mode_exec_star":
        ranked_fillable: list[dict] = []
        for row in quality_buyable:
            price, _, _ = _fill_price(row)
            if price and price > 0:
                enriched = dict(row)
                enriched["execution_price"] = float(price)
                ranked_fillable.append(enriched)
        if intelligence_config.mode != "on":
            # Reading selected names first must not re-rank the lot optimizer.
            ranked_fillable.sort(key=_candidate_rank)
        eligible_buyable = plan_board_lot_orders(
            ranked_fillable,
            nav=settled_nav,
            cash_limit=deployable_cash,
            fee_rate=fee_rate,
            price_key="execution_price",
            max_candidates=len(ranked_fillable) if intelligence_config.mode != "on" else PAPER_RESERVE_LIMIT,
            max_batch_ratio=deploy_ratio,
            target_scale=1.0,
            per_position_cash_cap=a.notional,
        )
        target_notional = (
            sum(float(row.get("mode_exec_planned_cash_out") or 0.0) for row in eligible_buyable)
            / len(eligible_buyable)
            if eligible_buyable else 0.0
        )
        baseline = eligible_buyable
        risk, decision = policy_context
        decision = kol_policy.load_decision(ROOT / "output/live/kol_policy/decisions",
                                            book="B", runtime="paper", now=datetime.now(A_SHARE_TZ), **policy_fence)
        if any(row.get("kol_mode_override") for row in baseline) and (
            decision.get("status") != "validated"
            or decision.get("decision_id") != decision_for_selection.get("decision_id")
            or decision.get("decision_sha256") != decision_for_selection.get("decision_sha256")
        ):
            no_buy_support("KOL_MODE_OVERRIDE_CHANGED_BEFORE_CONSUMPTION", context=(risk, decision))
            return
        eligible_buyable, policy_slots = paper_support.apply_buy_policy(
            baseline, decision, risk, kill_factor=ks_factor, fee_rate=fee_rate,
        )
        _paper_support_claim(a, risk, decision, baseline, policy_slots,
                             reason="POLICY_APPLIED", snapshot_sha256=snapshot_sha256,
                             strategy_adjudication=strategy_adjudication,
                             experiment_capture=experiment_capture)
        for slot in policy_slots:
            if slot["final_shares"] == 0:
                _append_skip({"ts": _now_iso(), "date": a.date, "book": "B",
                              "source": f"auto:{a.pick}", **slot})
        print(f"{a.date}: paper risk={risk['status']} / KOL={decision['status']}; "
              f"{len(eligible_buyable)}/{len(baseline)} baseline slots retained")
    elif a.notional is not None:
        eligible_buyable = list(quality_buyable)
        target_notional = a.notional
    elif a.quality_governor == "on":
        target_notional = deployable_cash / max(quality_slot_count, 1)
        eligible_buyable = _filter_affordable_fixed_slot(
            quality_buyable,
            target_notional,
            cash,
            fee_rate,
        )
    else:
        eligible_buyable, target_notional = _filter_affordable_equal_weight(
            quality_buyable, deployable_cash, cash, fee_rate
        )
    _append_quality_audit(_quality_audit_records(
        date_iso=a.date,
        pick=a.pick,
        mode=a.quality_governor,
        candidates=quality_candidates,
        actual_buy_codes={str(r.get("code") or "") for r in eligible_buyable},
        slot_count=quality_slot_count,
        deployable_cash=deployable_cash,
        target_notional=target_notional,
    ))
    if not eligible_buyable or target_notional <= 0:
        if a.pick == "mode_exec_star":
            paper_support.complete_consumption(ROOT, a.date, a.pick, entries=[])
        print(
            f"{a.date}: no affordable {a.pick} picks after board-lot filter "
            f"(cash={cash:.2f}, deployable={deployable_cash:.2f})"
        )
        return
    POS.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    run_fees = 0.0
    actual_b_entries = []
    actual_b_picks = []
    with POS.open("a", encoding="utf-8") as fh:
        for r in eligible_buyable:
            key = (a.date, r["code"])
            if key in existing:
                continue
            px, fill_basis, basket_rule = _fill_price(r)
            if not px:
                continue
            fill_meta = r.get("_paper_fill") if isinstance(r.get("_paper_fill"), dict) else {}
            px = float(px)
            affordable_notional = min(
                float(r.get("mode_exec_planned_cash_out") or target_notional),
                cash,
            )
            if a.pick == "mode_exec_star" and r.get("mode_exec_planned_shares"):
                shares = int(r["mode_exec_planned_shares"])
            else:
                shares = int((affordable_notional / (px * (1 + fee_rate))) / 100) * 100
            if shares < 100:
                continue
            gross_notional = round(shares * px, 2)
            entry_fee = round(gross_notional * fee_rate, 2)
            entry_cash_out = round(gross_notional + entry_fee, 2)
            if entry_cash_out > cash + 1e-6:
                continue
            cash = round(cash - entry_cash_out, 2)
            fh.write(accounts.position_jsonl_line({
                "book": "B",
                **({"paper_decision_support": r["paper_decision_support"]}
                   if "paper_decision_support" in r else {}),
                "code": r["code"], "name": r.get("name", ""), "entry_date": a.date,
                "entry_price": round(px, 3), "profile": a.profile, "shares": shares,
                "mode": r.get("mode"), "flags": r.get("flags"),
                "xcjw": r.get("xcjw"), "cjs": r.get("cjs"), "jsjl": r.get("jsjl"),
                "primary_score": r.get("primary_score"),
                "primary_score_label": r.get("primary_score_label"),
                "rank_score": r.get("rank_score"),
                "stock_rank_score": r.get("stock_rank_score"),
                "mode_confidence": r.get("mode_confidence"),
                "mode_state": r.get("mode_state"),
                "mode_state_reason": r.get("mode_state_reason"),
                "mode_state_window": r.get("mode_state_window"),
                "mode_evidence_source": r.get("mode_evidence_source"),
                "mode_evidence_latest_date": r.get("mode_evidence_latest_date"),
                "mode_evidence_days": r.get("mode_evidence_days"),
                "mode_evidence_signals": r.get("mode_evidence_signals"),
                "mode_evidence_market_days": r.get("mode_evidence_market_days"),
                "mode_evidence_effective_days": r.get("mode_evidence_effective_days"),
                "mode_evidence_weighting": r.get("mode_evidence_weighting"),
                "mode_return_raw": r.get("mode_return_raw"),
                "mode_alpha_pool": r.get("mode_alpha_pool"),
                "mode_alpha_pool_lcb80": r.get("mode_alpha_pool_lcb80"),
                "mode_alpha_market": r.get("mode_alpha_market"),
                "mode_alpha_market_lcb80": r.get("mode_alpha_market_lcb80"),
                "mode_exec_score": r.get("mode_exec_score"),
                "mode_exec_rank_score": r.get("mode_exec_rank_score"),
                "mode_exec_mode_confidence": r.get("mode_exec_mode_confidence"),
                "mode_exec_confidence_source": r.get("mode_exec_confidence_source"),
                "mode_exec_candidate_rank": r.get("mode_exec_candidate_rank"),
                "mode_exec_target_weight": r.get("mode_exec_target_weight"),
                "p_score": r.get("p_score"),
                "quality_tag": r.get("quality_tag"),
                "quality_governor_mode": a.quality_governor,
                "quality_governor_action": r.get("quality_governor_action"),
                "quality_governor_reason": r.get("quality_governor_reason"),
                "quality_slot_weight": r.get("quality_slot_weight"),
                "intelligence_trade_mode": a.intelligence_trade,
                "ai_intelligence_short_score": r.get("ai_intelligence_short_score"),
                "ai_intelligence_trade_score": r.get("ai_intelligence_trade_score"),
                "ai_intelligence_trade_rank": r.get("ai_intelligence_trade_rank"),
                "ai_intelligence_trade_reason": r.get("ai_intelligence_trade_reason"),
                "ai_intelligence_replaced_base_pick": bool(r.get("ai_intelligence_replaced_base_pick")),
                "ai_intelligence_base_pick": bool(r.get("ai_intelligence_base_pick")),
                "ai_hard_veto": bool(r.get("ai_hard_veto")),
                "gross_notional": gross_notional, "entry_fee": entry_fee,
                "entry_cash_out": entry_cash_out,
                "entry_price_basis": fill_basis,
                **({"fill_cost_evidence": fill_meta["fill_cost_evidence"],
                    "fill_eligibility_basis": fill_meta["fill_eligibility_basis"]}
                   if "fill_cost_evidence" in fill_meta else {}),
                "fill_window_start": a.fill_window_start,
                "fill_window_end": a.fill_window_end,
                "fill_window_high": fill_meta.get("fill_window_high"),
                "fill_window_low": fill_meta.get("fill_window_low"),
                "fill_window_vwap": fill_meta.get("fill_window_vwap"),
                "fill_window_last": fill_meta.get("fill_window_last"),
                "fill_limit_price": fill_meta.get("fill_limit_price"),
                "fill_window_time": fill_meta.get("fill_window_time"),
                "initial_fill_blocked": fill_meta.get("initial_fill_blocked"),
                "initial_fill_block_reason": fill_meta.get("initial_fill_block_reason"),
                "fill_retry": fill_meta.get("fill_retry"),
                "fill_retry_reason": fill_meta.get("fill_retry_reason"),
                "fill_retry_price": fill_meta.get("fill_retry_price"),
                "fill_fallback": fill_meta.get("fill_fallback"),
                "basket_price": round(float(r["basket_price"]), 3) if r.get("basket_price") else None,
                "basket_rule": basket_rule,
                "initial_capital": round(float(account.get("initial_capital", a.initial_capital)), 2),
                "fee_rate": fee_rate,
                "allocation_rule": (
                    (
                        f"mode_switch_nav_target_{float(r.get('mode_exec_target_weight') or 0.0):.1%}"
                        if a.pick == "mode_exec_star" else
                        f"rolling_cash_equal_weight_{deploy_ratio:.0%}"
                    )
                    + f"_cap_{max_total_exposure_ratio:.0%}"
                    + f"_quality_{a.quality_governor}"
                ),
                "status": "open", "source": f"auto:{a.pick}",
            }))
            _append_trade({
                "ts": _now_iso(), "date": a.date, "side": "BUY", "book": "B",
                **({"paper_decision_support": r["paper_decision_support"]}
                   if "paper_decision_support" in r else {}),
                "code": r["code"],
                "name": r.get("name", ""), "price": round(px, 3), "shares": shares,
                "gross_notional": gross_notional, "fee": entry_fee,
                "cash_after": cash, "source": f"auto:{a.pick}", "price_basis": fill_basis,
                **({"fill_cost_evidence": fill_meta["fill_cost_evidence"],
                    "fill_eligibility_basis": fill_meta["fill_eligibility_basis"]}
                   if "fill_cost_evidence" in fill_meta else {}),
                "primary_score": r.get("primary_score"),
                "p_score": r.get("p_score"),
                "mode": r.get("mode"),
                "mode_state": r.get("mode_state"),
                "mode_state_window": r.get("mode_state_window"),
                "mode_return_raw": r.get("mode_return_raw"),
                "mode_alpha_pool": r.get("mode_alpha_pool"),
                "mode_alpha_pool_lcb80": r.get("mode_alpha_pool_lcb80"),
                "mode_alpha_market": r.get("mode_alpha_market"),
                "mode_alpha_market_lcb80": r.get("mode_alpha_market_lcb80"),
                "mode_exec_score": r.get("mode_exec_score"),
                "mode_exec_rank_score": r.get("mode_exec_rank_score"),
                "mode_exec_mode_confidence": r.get("mode_exec_mode_confidence"),
                "mode_exec_target_weight": r.get("mode_exec_target_weight"),
                "quality_tag": r.get("quality_tag"),
                "quality_governor_mode": a.quality_governor,
                "intelligence_trade_mode": a.intelligence_trade,
                "ai_intelligence_short_score": r.get("ai_intelligence_short_score"),
                "ai_intelligence_trade_score": r.get("ai_intelligence_trade_score"),
                "ai_intelligence_trade_rank": r.get("ai_intelligence_trade_rank"),
                "ai_intelligence_trade_reason": r.get("ai_intelligence_trade_reason"),
                "ai_intelligence_replaced_base_pick": bool(r.get("ai_intelligence_replaced_base_pick")),
                "fill_window_start": a.fill_window_start,
                "fill_window_end": a.fill_window_end,
                "fill_window_high": fill_meta.get("fill_window_high"),
                "fill_window_vwap": fill_meta.get("fill_window_vwap"),
                "fill_window_last": fill_meta.get("fill_window_last"),
                "fill_limit_price": fill_meta.get("fill_limit_price"),
                "initial_fill_blocked": fill_meta.get("initial_fill_blocked"),
                "initial_fill_block_reason": fill_meta.get("initial_fill_block_reason"),
                "fill_retry": fill_meta.get("fill_retry"),
                "fill_retry_reason": fill_meta.get("fill_retry_reason"),
                "fill_retry_price": fill_meta.get("fill_retry_price"),
            })
            run_fees = round(run_fees + entry_fee, 2)
            n += 1
            actual_b_entries.append({"code": r["code"], "shares": shares, "price": round(px, 3),
                                     "entry_cash_out": entry_cash_out, "entry_fee": entry_fee})
            actual_b_picks.append(r)
    if n == 0:
        if a.pick == "mode_exec_star":
            paper_support.complete_consumption(ROOT, a.date, a.pick, entries=[])
        print(
            f"{a.date}: no {a.pick} positions recorded after fill/sizing checks "
            f"(cash={cash:.2f}, target_notional={target_notional:.2f})"
        )
        return
    account["cash"] = cash
    account["fee_rate"] = fee_rate
    account["last_buy_date"] = a.date
    account["total_fees"] = round(float(account.get("total_fees", 0.0)) + run_fees, 2)
    _save_account(account)
    if a.pick == "mode_exec_star":
        # Pair only the entries B actually booked, at exactly the final size.
        if not a.no_book_a:
            _record_book_a(actual_b_picks, a, fee_rate)
        paper_support.complete_consumption(ROOT, a.date, a.pick, entries=actual_b_entries)
    print(
        f"{a.date}: paper-recorded {n} {a.pick} positions -> {POS} "
        f"(cash_after={cash:.2f}, fee_rate={fee_rate:.4%}, "
        f"deploy_ratio={deploy_ratio:.0%}, exposure_budget={exposure_budget:.2f}, "
        f"target_notional={target_notional:.2f}/position, "
        f"quality_governor={a.quality_governor}, "
        f"intelligence_trade={a.intelligence_trade})"
    )


def _book_t_position_cost(row: dict) -> float:
    cost = _num(row.get("gross_notional"))
    if cost is not None and cost > 0:
        return cost
    cash_out = _num(row.get("entry_cash_out"))
    return float(cash_out or 0.0)


def _book_t_entry_before_today(row: dict, date_iso: str) -> bool:
    entry_date = str(row.get("entry_date") or "")[:10]
    return bool(entry_date and entry_date < str(date_iso)[:10])


def _book_t_hold_days(client: XiaocaoClient, row: dict, date_iso: str) -> int:
    entry_date = str(row.get("entry_date") or "")[:10]
    today = str(date_iso)[:10]
    if not entry_date or entry_date >= today:
        return 0
    try:
        rows = client.get_trade_cal(entry_date, today, "SSE", 1)
    except Exception:
        rows = []
    days: set[str] = set()
    if isinstance(rows, list):
        for item in rows:
            if not isinstance(item, dict):
                continue
            raw = item.get("calDate") or item.get("tradeDate") or item.get("date")
            if raw is None:
                continue
            text = str(raw)
            if len(text) == 8 and text.isdigit():
                text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
            else:
                text = text[:10]
            if entry_date <= text <= today:
                days.add(text)
    if days:
        return max(0, len(days) - 1)
    try:
        return max(0, (datetime.fromisoformat(today) - datetime.fromisoformat(entry_date)).days)
    except ValueError:
        return 0


def _book_t_rebalance_due(client: XiaocaoClient, row: dict, date_iso: str) -> bool:
    try:
        rebalance_days = int(row.get("trend_rebalance_days") or TREND_REBALANCE_R)
    except (TypeError, ValueError):
        rebalance_days = TREND_REBALANCE_R
    return _book_t_hold_days(client, row, date_iso) >= rebalance_days


def _mark_book_t_switch_context(row: dict, *, fee_rate: float) -> dict[str, str]:
    alignment = classify_trend_alignment(
        code=str(row.get("code") or ""),
        name=str(row.get("name") or ""),
        category_name=str(row.get("category_name") or ""),
        category_code=str(row.get("category_code") or ""),
    )
    row["trend_alignment"] = alignment["trend_alignment"]
    row["trend_alignment_reason"] = alignment["trend_alignment_reason"]
    row["trend_switch_policy"] = TREND_SWITCH_POLICY_HELD
    row["trend_switch_est_roundtrip_fee_bps"] = round(fee_rate * 2 * 10000, 2)
    return alignment


def _book_t_switch_exit_plan(
    client: XiaocaoClient,
    row: dict,
    *,
    date_iso: str,
    start_hhmm: str,
    end_hhmm: str,
    account: dict,
    exit_reason: str,
) -> dict | None:
    code = str(row.get("code") or "")
    shares = int(row.get("shares") or 0)
    if not code or shares <= 0:
        return None
    contract = None
    if has_explicit_instrument_contract(row):
        try:
            contract = contract_from_record(row, strict=True)
            assert contract is not None
        except InstrumentContractError:
            return None
        if shares % contract.lot_size:
            return None
        if not is_sellable(
            contract,
            entry_date=str(row.get("entry_date") or ""),
            as_of=date_iso,
        ):
            return None
    window = _fill_window_stats(
        client,
        code,
        date_iso,
        start_hhmm=start_hhmm,
        end_hhmm=end_hhmm,
        instrument_contract=(
            row
            if has_explicit_instrument_contract(row)
            else None
        ),
    )
    if not window:
        return None
    exit_price = _num(window.get("vwap"))
    if exit_price is None or exit_price <= 0:
        return None
    if contract is not None and contract.instrument_type == "etf":
        validation_reason, _validation_details = _validate_etf_market_facts(
            row,
            window,
            contract,
        )
        if validation_reason:
            return None
    fee_rate = float(
        contract.sell_fee_rate
        if contract is not None
        else (row.get("fee_rate") or account.get("fee_rate", DEFAULT_FEE_RATE))
    )
    gross = round(float(exit_price) * shares, 2)
    exit_fee = exit_fee_for(contract, gross) if contract is not None else round(gross * fee_rate, 2)
    cash_in = round(gross - exit_fee, 2)
    entry_cash_out = _num(row.get("entry_cash_out"))
    if entry_cash_out is None:
        entry_cash_out = round(
            float(row.get("gross_notional") or 0.0) + float(row.get("entry_fee") or 0.0),
            2,
        )
    realized = round(cash_in - float(entry_cash_out or 0.0), 2)
    return {
        "position": row,
        "exit_price": float(exit_price),
        "gross": gross,
        "exit_fee": exit_fee,
        "cash_in": cash_in,
        "realized_pnl": realized,
        "exit_reason": exit_reason,
        "open_cost": _book_t_position_cost(row),
        "fill_window_start": start_hhmm,
        "fill_window_end": end_hhmm,
        "fill_window_vwap": round(float(exit_price), 4),
        "fill_window_low": round(float(window["low"]), 4) if window.get("low") else None,
        "fill_window_high": round(float(window["high"]), 4) if window.get("high") else None,
        "fill_window_last": round(float(window["last"]), 4) if window.get("last") else None,
        "fill_window_time": window.get("time"),
    }


def _apply_book_t_switch_exit(plan: dict, account: dict, *, date_iso: str) -> dict:
    row = plan["position"]
    instrument_fields: dict[str, Any] = {}
    if has_explicit_instrument_contract(row):
        contract = contract_from_record(row, strict=True)
        assert contract is not None
        instrument_fields = contract_record_fields(contract)
    row.update({
        "status": "closed",
        "exit_date": date_iso,
        "exit_price": round(float(plan["exit_price"]), 4),
        "exit_fee": plan["exit_fee"],
        "exit_cash_in": plan["cash_in"],
        "realized_pnl": plan["realized_pnl"],
        "exit_reason": plan["exit_reason"],
        "trend_switch_execution": TREND_SWITCH_EXECUTION_EXIT,
        "trend_switch_fill_basis": "opening_window_vwap",
        "trend_switch_exit_window_start": plan.get("fill_window_start"),
        "trend_switch_exit_window_end": plan.get("fill_window_end"),
        "trend_switch_exit_window_vwap": plan.get("fill_window_vwap"),
        "trend_switch_exit_window_last": plan.get("fill_window_last"),
        **instrument_fields,
    })
    account["cash"] = round(float(account.get("cash", 0.0)) + float(plan["cash_in"]), 2)
    account["realized_pnl"] = round(
        float(account.get("realized_pnl", 0.0)) + float(plan["realized_pnl"]),
        2,
    )
    account["total_fees"] = round(
        float(account.get("total_fees", 0.0)) + float(plan["exit_fee"]),
        2,
    )
    account["last_sell_date"] = date_iso
    return {
        "ts": _now_iso(),
        "date": date_iso,
        "side": "SELL",
        "book": "T",
        "code": row.get("code"),
        "name": row.get("name", ""),
        "price": round(float(plan["exit_price"]), 4),
        "shares": int(row.get("shares") or 0),
        "gross_notional": plan["gross"],
        "fee": plan["exit_fee"],
        "cash_after": account["cash"],
        "realized_pnl": plan["realized_pnl"],
        "reason": plan["exit_reason"],
        "source": "auto:trend_book",
        "price_basis": "opening_window_vwap",
        "trend_switch_execution": TREND_SWITCH_EXECUTION_EXIT,
        "trend_alignment": row.get("trend_alignment"),
        "trend_alignment_reason": row.get("trend_alignment_reason"),
        "trend_switch_policy": row.get("trend_switch_policy"),
        "trend_switch_est_roundtrip_fee_bps": row.get("trend_switch_est_roundtrip_fee_bps"),
        "fill_window_start": plan.get("fill_window_start"),
        "fill_window_end": plan.get("fill_window_end"),
        "fill_window_vwap": plan.get("fill_window_vwap"),
        "fill_window_last": plan.get("fill_window_last"),
        **instrument_fields,
    }


def _record_book_t(client: XiaocaoClient, a, *, wait_for_fill_window: bool = False) -> None:
    """Record Book T trend paper positions.

    Book T is separate from Book B: same positions.jsonl, different `book`,
    account file, source, and exit profile. Same-code B/T overlap is allowed.
    """
    trend_ratio = float(a.trend_budget_ratio)
    if not (0 < trend_ratio <= 1):
        raise SystemExit("--trend-budget-ratio must be in (0, 1]")
    target_positions = max(1, int(a.trend_max_positions))
    max_exposure = float(a.trend_max_total_exposure_ratio)
    if not (0 < max_exposure <= 1):
        raise SystemExit("--trend-max-total-exposure-ratio must be in (0, 1]")

    trend_initial_capital = round(float(a.initial_capital) * trend_ratio, 2)
    account = _load_account(trend_initial_capital, a.fee_rate, path=ACCOUNT_T)
    fee_rate = float(account.get("fee_rate", a.fee_rate))

    positions = _load_positions_from_file(POS)
    existing: set[tuple[str, str]] = set()
    open_codes: set[str] = set()
    open_count = 0
    current_open_cost = 0.0
    existing_auto_for_date = 0
    switch_candidates: list[tuple[dict, str]] = []
    for row in positions:
        if row.get("book") != "T":
            continue
        existing.add((str(row.get("entry_date") or ""), str(row.get("code") or "")))
        if row.get("status", "open") == "open":
            open_count += 1
            if row.get("code"):
                open_codes.add(str(row.get("code")))
            current_open_cost += _book_t_position_cost(row)
            alignment = _mark_book_t_switch_context(row, fee_rate=fee_rate)
            if alignment["trend_alignment"] == "external" and _book_t_entry_before_today(row, a.date):
                switch_candidates.append((row, TREND_EXIT_POSTURE_MISMATCH))
            elif _book_t_rebalance_due(client, row, a.date):
                switch_candidates.append((row, TREND_EXIT_REBALANCE))
        if row.get("entry_date") == a.date and row.get("source") == "auto:trend_book":
            existing_auto_for_date += 1

    if existing_auto_for_date and not a.allow_additional:
        print(
            f"{a.date}: book T already paper-recorded {existing_auto_for_date} trend position(s); "
            "skip additional buys"
        )
        return

    empty_slots = max(0, target_positions - open_count)
    potential_slots = empty_slots + len(switch_candidates)
    if potential_slots <= 0:
        print(
            f"{a.date}: book T already has {open_count}/{target_positions} open position(s); "
            "no new buys; paired switches wait for a sellable old row and a replacement"
        )
        return

    if wait_for_fill_window:
        _wait_until_fill_window_complete(a.date, a.fill_window_end, a.fill_settle_seconds)

    switch_exit_plans: list[dict] = []
    for row, exit_reason in switch_candidates:
        plan = _book_t_switch_exit_plan(
            client,
            row,
            date_iso=a.date,
            start_hhmm=a.fill_window_start,
            end_hhmm=a.fill_window_end,
            account=account,
            exit_reason=exit_reason,
        )
        if plan is not None:
            switch_exit_plans.append(plan)

    available_slots = empty_slots + len(switch_exit_plans)
    if available_slots <= 0:
        print(
            f"{a.date}: book T already has {open_count}/{target_positions} open position(s); "
            "no new buys; paired switches wait for a sellable old row and a replacement"
        )
        return

    kol_reference = load_current_macheng_reference(
        getattr(
            a,
            "trend_kol_publication_ledger",
            DEFAULT_KOL_PUBLICATION_LEDGER,
        )
    )
    picks = generate_trend_picks(
        client,
        a.date,
        max_positions=target_positions + len(open_codes) + len(switch_exit_plans),
        kol_reference=kol_reference,
    )
    candidate_pool = [
        r for r in picks
        if (a.date, str(r.get("code") or "")) not in existing
        and str(r.get("code") or "") not in open_codes
        and r.get("open")
    ][: max(available_slots * 3, available_slots)]
    if not candidate_pool:
        print(f"{a.date}: book T — no new trend candidates after book-scoped duplicate checks")
        return

    buyable, skipped = _attach_fill_prices(
        client,
        candidate_pool,
        a.date,
        start_hhmm=a.fill_window_start,
        end_hhmm=a.fill_window_end,
        limit_premium_pct=a.limit_premium_pct,
    )
    for r in skipped:
        meta = r.get("_paper_fill") or {}
        print(
            f"{a.date}: book T SKIP {r.get('code')} {r.get('name')} — "
            f"{meta.get('skip_reason')} (limit {meta.get('fill_limit_price')}, "
            f"window low {meta.get('fill_window_low')}, realtime {meta.get('fill_window_last')})"
        )
        _append_skip({
            "ts": _now_iso(), "date": a.date, "book": "T", "code": r.get("code"),
            "name": r.get("name"), "source": "auto:trend_book",
            "reason": meta.get("skip_reason"),
            "detail": meta.get("skip_detail"),
            "limit_price": meta.get("fill_limit_price"),
            "window_low": meta.get("fill_window_low"),
            "window_vwap": meta.get("fill_window_vwap"),
            "window_last": meta.get("fill_window_last"),
            "basket_price": r.get("basket_price"), "open": r.get("open"),
            "category_code": r.get("category_code"),
            "category_rank": r.get("category_rank"),
            **_kol_reference_fields(r),
        })
    buyable = buyable[:available_slots]
    if not buyable:
        if switch_candidates:
            print(
                f"{a.date}: book T holds {len(switch_candidates)} switch candidate(s); "
                "no paired replacement filled, so exposure is kept"
            )
        else:
            print(f"{a.date}: book T all candidates skipped by opening fill model")
        return

    cash = float(account.get("cash", 0.0))
    planned_switch_count = min(len(switch_exit_plans), len(buyable))
    selected_switches = switch_exit_plans[:planned_switch_count]
    switch_cash_in = sum(float(p["cash_in"]) for p in selected_switches)
    switched_open_cost = sum(float(p["open_cost"]) for p in selected_switches)
    plan_cash = round(cash + switch_cash_in, 2)
    plan_open_cost = max(0.0, current_open_cost - switched_open_cost)
    exposure_budget = max(
        0.0,
        float(account.get("initial_capital", trend_initial_capital)) * max_exposure - plan_open_cost,
    )
    slot_notional = min(plan_cash, exposure_budget) / max(available_slots, 1)
    if slot_notional <= 0:
        print(
            f"{a.date}: book T exposure budget exhausted "
            f"(cash_T={cash:.2f}, open_cost_T={current_open_cost:.2f}, "
            f"switch_ready={planned_switch_count})"
        )
        return

    POS.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    run_fees = 0.0
    new_rows: list[dict] = []
    new_trades: list[dict] = []
    cash = plan_cash
    for r in buyable:
        if n >= len(buyable):
            break
        px, fill_basis, basket_rule = _fill_price(r)
        if not px:
            continue
        px = float(px)
        fill_meta = r.get("_paper_fill") if isinstance(r.get("_paper_fill"), dict) else {}
        contract = None
        if has_explicit_instrument_contract(r):
            try:
                contract = contract_from_record(r, strict=True)
            except InstrumentContractError:
                continue
        if contract is not None:
            shares = shares_for_budget(
                contract,
                price=px,
                budget=min(slot_notional, cash),
            )
            lot_size = contract.lot_size
            entry_fee_rate = contract.buy_fee_rate
            exit_fee_rate = contract.sell_fee_rate
        else:
            lot_size = 100
            entry_fee_rate = fee_rate
            exit_fee_rate = fee_rate
            shares = int((min(slot_notional, cash) / (px * (1 + entry_fee_rate))) / lot_size) * lot_size
        if shares < lot_size:
            continue
        contract_row_fields: dict[str, Any] = {}
        contract_trade_fields: dict[str, Any] = {}
        if contract is not None:
            contract_row_fields = contract_record_fields(
                contract,
                include_market_data=True,
                include_provenance=True,
            )
            contract_trade_fields = contract_record_fields(contract)
        gross_notional = round(shares * px, 2)
        entry_fee = (
            entry_fee_for(contract, gross_notional)
            if contract is not None
            else round(gross_notional * entry_fee_rate, 2)
        )
        entry_cash_out = round(gross_notional + entry_fee, 2)
        if entry_cash_out > cash + 1e-6:
            continue
        cash = round(cash - entry_cash_out, 2)
        row = {
            "book": "T",
            "code": r["code"],
            "name": r.get("name", ""),
            "entry_date": a.date,
            "entry_price": round(px, 3),
            "profile": "trend",
            "shares": shares,
            "mode": r.get("mode"),
            "is_main_line": r.get("is_main_line"),
            "is_big_cap": r.get("is_big_cap"),
            "category_code": r.get("category_code"),
            "category_name": r.get("category_name"),
            "category_rank": r.get("category_rank"),
            "category_score": r.get("category_score"),
            "trend_score": r.get("trend_score"),
            "trend_num": r.get("trend_num"),
            "trend_lookback_days": r.get("trend_lookback_days"),
            "trend_rebalance_days": r.get("trend_rebalance_days", TREND_REBALANCE_R),
            "trend_trail_dd_pct": r.get("trend_trail_dd_pct", TREND_TRAIL_DD),
            "tradableAShare": r.get("tradableAShare"),
            **contract_row_fields,
            "trend_alignment": r.get("trend_alignment"),
            "trend_alignment_reason": r.get("trend_alignment_reason"),
            "trend_switch_policy": r.get("trend_switch_policy"),
            "trend_switch_execution": (
                TREND_SWITCH_EXECUTION_REPLACEMENT if n < planned_switch_count else None
            ),
            "gross_notional": gross_notional,
            "entry_fee": entry_fee,
            "entry_cash_out": entry_cash_out,
            "entry_price_basis": fill_basis,
            **({"fill_cost_evidence": fill_meta["fill_cost_evidence"],
                "fill_eligibility_basis": fill_meta["fill_eligibility_basis"]}
               if "fill_cost_evidence" in fill_meta else {}),
            "fill_window_start": a.fill_window_start,
            "fill_window_end": a.fill_window_end,
            "fill_window_high": fill_meta.get("fill_window_high"),
            "fill_window_low": fill_meta.get("fill_window_low"),
            "fill_window_vwap": fill_meta.get("fill_window_vwap"),
            "fill_window_last": fill_meta.get("fill_window_last"),
            "fill_limit_price": fill_meta.get("fill_limit_price"),
            "fill_window_time": fill_meta.get("fill_window_time"),
            "initial_fill_blocked": fill_meta.get("initial_fill_blocked"),
            "initial_fill_block_reason": fill_meta.get("initial_fill_block_reason"),
            "fill_retry": fill_meta.get("fill_retry"),
            "fill_retry_reason": fill_meta.get("fill_retry_reason"),
            "fill_retry_price": fill_meta.get("fill_retry_price"),
            "fill_fallback": fill_meta.get("fill_fallback"),
            "basket_price": round(float(r["basket_price"]), 3) if r.get("basket_price") else None,
            "basket_rule": basket_rule,
            "initial_capital": round(float(account.get("initial_capital", trend_initial_capital)), 2),
            "fee_rate": entry_fee_rate,
            "allocation_rule": (
                f"book_t_trend_budget_{trend_ratio:.0%}"
                f"_slots_{target_positions}"
                f"_cap_{max_exposure:.0%}"
            ),
            "status": "open",
            "source": "auto:trend_book",
            "reason": r.get("reason"),
            **_kol_reference_fields(r),
        }
        new_rows.append(row)
        new_trades.append({
            "ts": _now_iso(), "date": a.date, "side": "BUY", "book": "T",
            "code": r["code"], "name": r.get("name", ""),
            "price": round(px, 3), "shares": shares,
            "gross_notional": gross_notional, "fee": entry_fee,
            **contract_trade_fields,
            "cash_after": cash, "source": "auto:trend_book",
            "price_basis": fill_basis,
            **({"fill_cost_evidence": fill_meta["fill_cost_evidence"],
                "fill_eligibility_basis": fill_meta["fill_eligibility_basis"]}
               if "fill_cost_evidence" in fill_meta else {}),
            "category_code": r.get("category_code"),
            "category_rank": r.get("category_rank"),
            "trend_score": r.get("trend_score"),
            "trend_alignment": r.get("trend_alignment"),
            "trend_alignment_reason": r.get("trend_alignment_reason"),
            "trend_switch_policy": r.get("trend_switch_policy"),
            "trend_switch_execution": (
                TREND_SWITCH_EXECUTION_REPLACEMENT if n < planned_switch_count else None
            ),
            "fill_window_start": a.fill_window_start,
            "fill_window_end": a.fill_window_end,
            "fill_window_vwap": fill_meta.get("fill_window_vwap"),
            "fill_window_last": fill_meta.get("fill_window_last"),
            "fill_limit_price": fill_meta.get("fill_limit_price"),
            **_kol_reference_fields(r),
        })
        run_fees = round(run_fees + entry_fee, 2)
        n += 1

    actual_switch_count = min(planned_switch_count, n)
    selected_switches = selected_switches[:actual_switch_count]
    if actual_switch_count < planned_switch_count:
        # Rewind the unused switch proceeds before mutating account/positions.
        unused = switch_exit_plans[actual_switch_count:planned_switch_count]
        cash = round(cash - sum(float(p["cash_in"]) for p in unused), 2)

    if n == 0:
        print(
            f"{a.date}: book T no positions recorded after fill/sizing checks "
            f"(cash_T={cash:.2f}, slot_notional={slot_notional:.2f})"
        )
        return
    switch_trades = [
        _apply_book_t_switch_exit(plan, account, date_iso=a.date)
        for plan in selected_switches
    ]
    account["cash"] = cash
    account["fee_rate"] = fee_rate
    account["last_buy_date"] = a.date
    account["total_fees"] = round(float(account.get("total_fees", 0.0)) + run_fees, 2)
    accounts.commit_ledger_transaction(
        live_dir=POS.parent,
        positions=positions + new_rows,
        positions_path=POS,
        account=account,
        account_path=ACCOUNT_T,
        new_trades=switch_trades + new_trades,
        trades_path=TRADES,
    )
    print(
        f"{a.date}: book T paper-recorded {n} trend position(s), "
        f"paired_switches={len(selected_switches)} -> {POS} "
        f"(cash_T_after={cash:.2f}, initial_T={float(account.get('initial_capital', trend_initial_capital)):.2f}, "
        f"slot_notional={slot_notional:.2f}, trail_dd={TREND_TRAIL_DD:.1f}%, "
        f"rebalance_days={TREND_REBALANCE_R}, "
        f"macheng_ref={kol_reference.get('status', 'unavailable')})"
    )


def _kill_switch_factor() -> tuple[float, str]:
    """Deploy throttle from book A (the validated reference policy): when even
    the no-stop next-close book is bleeding, the tape is bad — cut book B's
    deploy. Sensor stays alive: book A keeps recording regardless (it is
    virtual), only book B buying is throttled.
      last 5 exit-days cum return < -5%  -> factor 0   (pause B buys)
      last 5 exit-days cum return < -3%  -> factor 0.5 (halve deploy)
    Backtested index/regime gates all failed train+test consistency
    (backtest_deploy_gate.py), so performance of the validated book is the
    only deploy control."""
    closed = [
        p for p in _load_positions_from_file(POS)
        if p.get("book") == "A" and p.get("status") == "closed"
        and p.get("exit_date") and p.get("entry_cash_out")
    ]
    if not closed:
        return 1.0, "book A has no closed trades yet"
    exit_days = sorted({p["exit_date"] for p in closed})[-5:]
    window = [p for p in closed if p["exit_date"] in exit_days]
    cash_out = sum(float(p["entry_cash_out"]) for p in window)
    pnl = sum(float(p.get("realized_pnl") or 0.0) for p in window)
    cum = pnl / cash_out * 100 if cash_out > 0 else 0.0
    desc = f"book A last {len(exit_days)} exit-day(s) cum {cum:+.2f}%"
    if cum < -5.0:
        return 0.0, f"KILL-SWITCH PAUSE: {desc} < -5%"
    if cum < -3.0:
        return 0.5, f"KILL-SWITCH HALVE: {desc} < -3%"
    return 1.0, desc


def _record_book_a(picks: list[dict], a, fee_rate: float) -> None:
    """Book A = the reference exit policy: same fillable picks and same paper
    entry price and planned shares as book B, then sell at next close with no
    stop. Pure accounting book (settled by settle_book_a.py at eod) — never
    monitored or stop-managed. Keeping entry and size aligned prevents the A/B
    spread from mixing allocation drift into the exit-policy comparison."""
    account = _load_account(a.initial_capital, fee_rate, path=ACCOUNT_A)
    existing = set()
    open_codes = set()
    for r in _load_positions_from_file(POS):
        if r.get("book", "B") != "A":
            continue
        existing.add((r.get("entry_date"), r.get("code")))
        if r.get("status", "open") == "open":
            open_codes.add(r.get("code"))
    buyable = []
    for r in picks:
        if (a.date, r.get("code")) in existing or r.get("code") in open_codes:
            continue
        if not _fill_price(r)[0]:
            continue
        buyable.append(r)
    if not buyable:
        print(f"{a.date}: book A — no new buyable picks")
        return
    cash = float(account.get("cash", 0.0))
    deployable = cash * float(a.deploy_ratio)
    target = deployable / len(buyable)
    n = 0
    with POS.open("a", encoding="utf-8") as fh:
        for r in buyable:
            px, fill_basis, basket_rule = _fill_price(r)
            if not px:
                continue
            fill_meta = r.get("_paper_fill") if isinstance(r.get("_paper_fill"), dict) else {}
            px = float(px)
            planned_shares = int(_num(r.get("mode_exec_planned_shares")) or 0)
            if a.pick == "mode_exec_star" and planned_shares >= 100:
                shares = planned_shares
            else:
                shares = int((min(target, cash) / (px * (1 + fee_rate))) / 100) * 100
            if shares < 100:
                continue
            gross = round(shares * px, 2)
            fee = round(gross * fee_rate, 2)
            cash_out = round(gross + fee, 2)
            if cash_out > cash + 1e-6:
                continue
            cash = round(cash - cash_out, 2)
            fh.write(accounts.position_jsonl_line({
                "book": "A",
                "code": r["code"], "name": r.get("name", ""), "entry_date": a.date,
                "entry_price": round(px, 3), "profile": "v5_nextclose", "shares": shares,
                "mode": r.get("mode"),
                "mode_state": r.get("mode_state"),
                "mode_exec_target_weight": r.get("mode_exec_target_weight"),
                "gross_notional": gross, "entry_fee": fee, "entry_cash_out": cash_out,
                "entry_price_basis": fill_basis,
                **({"fill_cost_evidence": fill_meta["fill_cost_evidence"],
                    "fill_eligibility_basis": fill_meta["fill_eligibility_basis"]}
                   if "fill_cost_evidence" in fill_meta else {}),
                "fill_window_start": a.fill_window_start,
                "fill_window_end": a.fill_window_end,
                "fill_window_high": fill_meta.get("fill_window_high"),
                "fill_window_low": fill_meta.get("fill_window_low"),
                "fill_window_vwap": fill_meta.get("fill_window_vwap"),
                "fill_window_last": fill_meta.get("fill_window_last"),
                "fill_limit_price": fill_meta.get("fill_limit_price"),
                "fill_window_time": fill_meta.get("fill_window_time"),
                "initial_fill_blocked": fill_meta.get("initial_fill_blocked"),
                "initial_fill_block_reason": fill_meta.get("initial_fill_block_reason"),
                "fill_retry": fill_meta.get("fill_retry"),
                "fill_retry_reason": fill_meta.get("fill_retry_reason"),
                "fill_retry_price": fill_meta.get("fill_retry_price"),
                "fill_fallback": fill_meta.get("fill_fallback"),
                "basket_price": round(float(r["basket_price"]), 3) if r.get("basket_price") else None,
                "basket_rule": basket_rule,
                "fee_rate": fee_rate,
                "initial_capital": round(float(account.get("initial_capital", a.initial_capital)), 2),
                "status": "open", "source": f"auto:{a.pick}:bookA",
            }))
            _append_trade({
                "ts": _now_iso(), "date": a.date, "side": "BUY", "book": "A",
                "code": r["code"], "name": r.get("name", ""), "price": round(px, 3),
                "shares": shares, "gross_notional": gross, "fee": fee,
                "cash_after": cash, "source": f"auto:{a.pick}:bookA",
                "price_basis": fill_basis,
                **({"fill_cost_evidence": fill_meta["fill_cost_evidence"],
                    "fill_eligibility_basis": fill_meta["fill_eligibility_basis"]}
                   if "fill_cost_evidence" in fill_meta else {}),
                "fill_window_start": a.fill_window_start,
                "fill_window_end": a.fill_window_end,
                "fill_window_high": fill_meta.get("fill_window_high"),
                "fill_window_vwap": fill_meta.get("fill_window_vwap"),
                "fill_window_last": fill_meta.get("fill_window_last"),
                "fill_limit_price": fill_meta.get("fill_limit_price"),
                "initial_fill_blocked": fill_meta.get("initial_fill_blocked"),
                "initial_fill_block_reason": fill_meta.get("initial_fill_block_reason"),
                "fill_retry": fill_meta.get("fill_retry"),
                "fill_retry_reason": fill_meta.get("fill_retry_reason"),
                "fill_retry_price": fill_meta.get("fill_retry_price"),
            })
            n += 1
    if n:
        account["cash"] = cash
        account["fee_rate"] = fee_rate
        account["last_buy_date"] = a.date
        _save_account(account, path=ACCOUNT_A)
    print(f"{a.date}: book A recorded {n} position(s) at book-B-aligned entry fill (cash_A={cash:.2f})")


def _load_positions_from_file(path: Path) -> list[dict]:
    return accounts.load_positions(path)


def _morning_support_receipt(a, freeze):
    if not getattr(a, 'kol_review_receipt', None):
        return None
    from xiaocao.live.paper_morning_kol import read_support
    try:
        return read_support(a.kol_review_receipt, a.date, freeze,
                            Path(os.environ['XIAOCAO_DAILY_RUN_DIR']))
    except (OSError, ValueError, KeyError, TypeError):
        return {'status': 'deferred', 'reason': 'PAPER_KOL_SUPPORT_RECEIPT_UNPROVEN'}


def _prepare_opening_high(a) -> None:
    """Collect source proof outside the ledger lock, then reload under it.

    The original immutable producer batch supplies the code universe only;
    adjudication, allocation, risk and consumption still run once under lock.
    """
    from xiaocao.live.morning_bundle import acquire_bundle, resolve_receipt, read_consumed_rows
    from xiaocao.live.paper_opening_high import capture_opening_high
    live_dir = ROOT / "output/live"
    receipt = (json.loads(a.morning_freeze_receipt.read_bytes()) if a.morning_freeze_receipt
               else acquire_bundle(live_dir, a.date))
    receipt = resolve_receipt(receipt, a.date, live_dir=live_dir)
    rows = read_consumed_rows(receipt, a.date, live_dir=live_dir)
    rows = [row for row in rows if row.get('date') == a.date and row.get('is_live')
            and row.get('book', 'B') == 'B']
    support = _morning_support_receipt(a, receipt)
    policy = kol_policy.load_decision(ROOT/'output/live/kol_policy/decisions', 'B', 'paper',
        datetime.now(A_SHARE_TZ), **kol_policy.review_publication_fence(support))
    derived = adjudicate_book_b(rows, policy, freeze=receipt, runtime='paper', support_receipt=support)
    plan = _opening_high_plan(derived.rows)
    codes = plan["capture_codes"]
    proofs = (capture_opening_high(XiaocaoClient(minimum_request_interval=1, timeout=3, retries=0),
                                  codes, a.date) if codes else {})
    a._opening_high_snapshot_sha256 = receipt["snapshot_raw_sha256"]
    a._opening_high_proofs = proofs
    binding = {"automation_id": os.environ.get("CODEX_AUTOMATION_ID"),
               "thread_id": os.environ.get("CODEX_THREAD_ID"),
               "run_dir": os.environ.get("XIAOCAO_DAILY_RUN_DIR"),
               "snapshot_raw_sha256": receipt["snapshot_raw_sha256"],
               "checkpoint_sha256": receipt.get("checkpoint_sha256")}
    for proof in proofs.values():
        proof["binding"] = binding
    artifact = {"schema_version": "paper-opening-high-capture.v2", "date": a.date,
                "binding": binding, "proofs": proofs,
                **plan,
                "capture_adjudication": derived.receipt,
                'adjudication_sha256': derived.receipt['receipt_sha256'],
                'observation_status': 'eligible_cost_capture' if codes else 'no_eligible_candidate'}
    artifact["sha256"] = canonical_sha256(artifact)
    directory = Path(os.environ.get("XIAOCAO_DAILY_RUN_DIR") or live_dir / "paper_opening_high")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"paper-opening-high-{a.date}.json"
    with path.open("x", encoding="utf-8") as handle:
        json.dump(artifact, handle, ensure_ascii=False, sort_keys=True, allow_nan=False)
        handle.write("\n")
    a._opening_high_capture_path = path
    a._opening_high_capture_sha256 = artifact["sha256"]
    print(f"{a.date}: opening HIGH capture -> {path}; sha256={artifact['sha256']}")


def main() -> None:
    args = _parse_args()
    # Retain original exact-once ownership before any timed source collection.
    already_consumed = (not args.trend_only and args.pick == "mode_exec_star"
                        and paper_support.read_consumption(ROOT, args.date, args.pick) is not None)
    if not args.trend_only and args.pick == "mode_exec_star" and not args.no_wait_fill_window and not already_consumed:
        if (args.fill_window_start, args.fill_window_end) != ("0930", "0931"):
            raise ValueError("FIRST_MINUTE_WINDOW_REQUIRED")
        if args.allow_legacy_snapshots:
            raise ValueError("FIRST_MINUTE_CAPTURE_REQUIRES_IMMUTABLE_BUNDLE")
        _prepare_opening_high(args)
        if args._opening_high_proofs:
            _wait_until_fill_window_complete(args.date, args.fill_window_end, args.fill_settle_seconds)
        args.no_wait_fill_window = True
    if args.trend_only and not args.no_wait_fill_window:
        _parse_hhmm(args.fill_window_start)
        _parse_hhmm(args.fill_window_end)
        _validate_fill_window(args.fill_window_start, args.fill_window_end)
        _wait_until_fill_window_complete(args.date, args.fill_window_end, args.fill_settle_seconds)
        args.no_wait_fill_window = True
    with accounts.ledger_lock(accounts.ledger_lock_path(POS.parent)):
        accounts.recover_ledger_transaction(POS.parent)
        _main_locked(args)
    if not args.trend_only and args.pick == "mode_exec_star" and os.environ.get("CODEX_AUTOMATION_ID"):
        terminal = paper_support.read_consumption_result(ROOT, args.date, args.pick)
        if terminal and terminal["status"] in {"source_blocked", "bought_source_blocked"}:
            raise RuntimeError("FIRST_MINUTE_SOURCE_BLOCKED: original result is terminal; repair next run, never replay")


if __name__ == "__main__":
    main()
