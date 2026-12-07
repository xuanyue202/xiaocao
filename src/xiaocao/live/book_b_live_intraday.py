"""Book B live intraday decisions and handoff to the execution port.

The module owns decision/lifecycle state, not broker clicks.  It reconciles
existing durable plans first, consumes fresh broker positions/orders/trades
plus the funds summary embedded in the positions capture,
projects Xiaocao-owned lots, records deterministic decisions, and hands newly
authorized SELL intents to the existing ``TradingExecution`` port exactly
once.  Real submission remains entirely behind that port's two-key gate.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from .book_b_live_lifecycle import (
    BookBLiveAccountState,
    BookBLiveOwnedLot,
    open_execution_plan_ids,
    project_book_b_live_account,
    project_book_b_sellable,
    write_book_b_live_settlement,
)
from .book_b_live_morning import (
    bind_durable_live_plan_intents,
    reconcile_open_book_b_plans,
)
from .trading_execution import ExecutionReceipt, TradePlan
from .book_b_live_recovery import check_monitor_pending_plans
from .trading_runner import frozen_rows_digest
from .kol_policy import exit_adjustment
from .live_decision_support import bind_plan_audit, evaluate_live_risk, read_policy
from .morning_bundle import acquire_bundle, bundle_required, read_consumed_rows


_AUTHORIZED_REASONS = frozenset(
    {"AI_EVENT_RISK_EXIT", "HARD_STOP", "TRAILING_STOP", "EOD_DISCIPLINE_1455", "KOL_DISCRETIONARY_EXIT"}
)
_AUTHORIZED_PHASES = {
    "AI_EVENT_RISK_EXIT": "event_risk",
    "HARD_STOP": "risk_floor",
    "TRAILING_STOP": "eod_discipline",
    "EOD_DISCIPLINE_1455": "eod_discipline",
    "KOL_DISCRETIONARY_EXIT": "kol_discretionary",
}
_INTRADAY_IMMEDIATE_REASONS = frozenset({"AI_EVENT_RISK_EXIT", "HARD_STOP", "KOL_DISCRETIONARY_EXIT"})
_LIVE_PHASES = frozenset({"opening", "sparse", "precheck", "closing", "eod"})


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


@contextmanager
def _checkpoint_lock(state_dir: Path):
    path = Path(state_dir) / "book_b_live_checkpoint.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("LIVE_BOOK_B_CHECKPOINT_ALREADY_RUNNING") from exc
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _intent_path(state_dir: Path, plan_id: str) -> Path:
    digest = hashlib.sha256(plan_id.encode("utf-8")).hexdigest()[:24]
    return Path(state_dir) / "plan_intents" / f"{digest}.json"


def _china_trade_deadline(trade_date: str) -> datetime:
    return datetime.fromisoformat(str(trade_date)[:10]).replace(
        hour=14,
        minute=57,
        second=0,
        microsecond=0,
        tzinfo=ZoneInfo("Asia/Shanghai"),
    ).astimezone(timezone.utc)


def _continuous_auction(current: datetime, trade_date: str) -> bool:
    local = current.astimezone(ZoneInfo("Asia/Shanghai"))
    if local.date().isoformat() != str(trade_date)[:10]:
        return False
    clock = (local.hour, local.minute, local.second)
    return (9, 30, 0) <= clock < (11, 30, 0) or (13, 0, 0) <= clock < (14, 57, 0)


def _closing_discipline_window(current: datetime, trade_date: str) -> bool:
    local = current.astimezone(ZoneInfo("Asia/Shanghai"))
    if local.date().isoformat() != str(trade_date)[:10]:
        return False
    clock = (local.hour, local.minute, local.second)
    return (14, 45, 0) <= clock < (14, 57, 0)


def _eod_settlement_window(current: datetime, trade_date: str) -> bool:
    local = current.astimezone(ZoneInfo("Asia/Shanghai"))
    return bool(
        local.date().isoformat() == str(trade_date)[:10]
        and (local.hour, local.minute, local.second) >= (15, 0, 0)
    )


def _snapshot_observed_at(snapshot: dict[str, Any]) -> datetime:
    try:
        observed = datetime.fromisoformat(
            str(snapshot.get("observed_at") or "").replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise ValueError("LIVE_BOOK_B_BROKER_SNAPSHOT_TIME_UNPROVEN") from exc
    if observed.tzinfo is None:
        raise ValueError("LIVE_BOOK_B_BROKER_SNAPSHOT_TIME_UNPROVEN")
    return observed


def _sell_limit_price(latest_price: object, down_price: object,
                      best_bid_price: object = None,
                      best_bid_volume: object = None) -> tuple[float, str]:
    try:
        price = float(latest_price)
    except (TypeError, ValueError) as exc:
        raise ValueError("LIVE_SELL_PRICE_UNPROVEN") from exc
    if not math.isfinite(price) or price <= 0:
        raise ValueError("LIVE_SELL_PRICE_UNPROVEN")
    try:
        floor = float(down_price)
    except (TypeError, ValueError) as exc:
        raise ValueError("LIVE_SELL_PRICE_UNPROVEN") from exc
    if not math.isfinite(floor) or floor <= 0 or floor > price:
        raise ValueError("LIVE_SELL_PRICE_UNPROVEN")
    try:
        bid = float(best_bid_price)
        volume = float(best_bid_volume)
    except (TypeError, ValueError):
        bid = volume = 0.0
    if math.isfinite(bid) and math.isfinite(volume) and floor <= bid <= price * 1.01 and volume > 0:
        return max(floor, math.floor((min(price, bid) - 0.01 + 1e-9) * 100) / 100), "best_bid_minus_tick"
    # No proved best bid: leave a bounded 0.5% crossing allowance rather than
    # parking at the last trade. The exchange down limit remains the floor.
    return max(floor, math.floor((price * 0.995 + 1e-9) * 100) / 100), "latest_minus_half_percent"


def load_monitor_contexts(
    freeze_dir: Path,
    lots: Iterable[BookBLiveOwnedLot],
) -> dict[str, dict[str, Any]]:
    """Recover immutable monitor priors from each filled BUY's dated freeze."""
    allowed = {
        "profile",
        "mode",
        "flags",
        "xcjw",
        "jsjl",
        "fee_rate",
        "instrument_type",
        "settlement_cycle",
        "lot_size",
        "buy_fee_rate",
        "sell_fee_rate",
    }
    contexts: dict[str, dict[str, Any]] = {}
    grouped: dict[str, list[BookBLiveOwnedLot]] = {}
    for lot in lots:
        from .experimental_monitor import load_experimental_context
        experimental = load_experimental_context(Path(freeze_dir), lot)
        if experimental is not None:
            contexts[lot.owned_lot_id] = experimental
            continue
        grouped.setdefault(lot.entry_date, []).append(lot)
    for entry_date, dated_lots in grouped.items():
        root = Path(freeze_dir)
        commitment = root / f"morning_bundle_commit_{entry_date}.json"
        legacy = root / f"book_b_live_freeze_{entry_date}.jsonl"
        if bundle_required(entry_date) and not commitment.exists():
            raise ValueError(f"LIVE_BOOK_B_MONITOR_COMMITMENT_MISSING:{entry_date}")
        if commitment.exists():
            bundle = acquire_bundle(root, entry_date, repair=False)
            if bundle.get("status") != "ready":
                raise ValueError(f"LIVE_BOOK_B_MONITOR_FREEZE_UNPROVEN:{entry_date}")
            rows = read_consumed_rows(bundle, entry_date, live_dir=root)
            path = commitment
        else:
            # Pre-bundle lots retain their original immutable legacy reference.
            # A failed committed bundle never falls through to this branch.
            path = legacy
            if not path.is_file():
                raise ValueError(f"LIVE_BOOK_B_MONITOR_FREEZE_MISSING:{entry_date}")
            rows: list[dict[str, Any]] = []
            try:
                with path.open(encoding="utf-8") as stream:
                    for line in stream:
                        if not line.strip():
                            continue
                        row = json.loads(line)
                        if not isinstance(row, dict):
                            raise ValueError
                        rows.append(row)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                raise ValueError(f"LIVE_BOOK_B_MONITOR_FREEZE_INVALID:{entry_date}") from exc
        digest = frozen_rows_digest(rows)
        for lot in dated_lots:
            match = re.fullmatch(
                r"(?P<path>.+):(?P<date>\d{4}-\d{2}-\d{2}):"
                r"sha256:(?P<digest>[0-9a-f]{64}):(?P<code>[^:]+)",
                lot.snapshot_ref,
            )
            if (
                match is None
                or Path(match.group("path")).resolve() != path.resolve()
                or match.group("date") != entry_date
                or match.group("digest") != digest
                or match.group("code") != lot.code
            ):
                raise ValueError(
                    f"LIVE_BOOK_B_MONITOR_FREEZE_BINDING_MISMATCH:{lot.code}"
                )
            matches = [
                row
                for row in rows
                if str(row.get("code") or "") == lot.code
                and str(row.get("book") or "B").upper() == "B"
            ]
            if len(matches) != 1:
                raise ValueError(f"LIVE_BOOK_B_MONITOR_CONTEXT_UNPROVEN:{lot.code}")
            contexts[lot.owned_lot_id] = {
                key: matches[0][key]
                for key in allowed
                if key in matches[0] and matches[0][key] not in (None, "")
            }
    return contexts


class BookBLiveDecisionLedger:
    """Append-only, hash-chained decision ledger with decision-id idempotency."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    def _locked(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+", encoding="utf-8")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return handle

    def _rows(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows: list[dict[str, Any]] = []
        try:
            with self.path.open(encoding="utf-8") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError
                    rows.append(row)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("LIVE_BOOK_B_DECISION_LEDGER_INVALID") from exc
        previous: str | None = None
        for row in rows:
            event = dict(row)
            claimed = str(event.pop("event_hash", ""))
            if event.get("previous_hash") != previous or _sha256(event) != claimed:
                raise ValueError("LIVE_BOOK_B_DECISION_CHAIN_BROKEN")
            previous = claimed
        return rows

    def append(self, decision: dict[str, Any]) -> dict[str, Any]:
        handle = self._locked()
        try:
            rows = self._rows()
            matches = [row for row in rows if row.get("decision_id") == decision.get("decision_id")]
            if matches:
                comparable = dict(matches[-1])
                comparable.pop("event_hash", None)
                comparable.pop("previous_hash", None)
                comparable.pop("recorded_at", None)
                if comparable != decision:
                    raise ValueError("LIVE_BOOK_B_DECISION_IMMUTABILITY_VIOLATION")
                return matches[-1]
            event = {
                **decision,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "previous_hash": rows[-1].get("event_hash") if rows else None,
            }
            event["event_hash"] = _sha256(event)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            return event
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()


@dataclass(frozen=True)
class BookBLiveIntradayReceipt:
    trade_date: str
    phase: str
    status: str
    reason: str
    account: dict[str, Any] | None
    decisions: tuple[dict[str, Any], ...]
    execution_receipts: tuple[dict[str, Any], ...]
    reconciliation_receipts: tuple[dict[str, Any], ...]
    settlement: dict[str, Any] | None = None
    risk_receipt: dict[str, Any] | None = None
    deferred_buy_plan_ids: tuple[str, ...] = ()
    deferred_monitor_lots: tuple[dict, ...] = ()
    broker_snapshot: dict[str, Any] | None = None
    eod_review: dict[str, Any] | None = None
    order_wait: dict[str, Any] | None = None
    batch_failure: str | None = None

    def as_dict(self) -> dict[str, Any]:
        from .readiness_scope import account_readiness
        value = asdict(self)
        value['readiness_scope'] = account_readiness(self.account, self.risk_receipt)
        return value


def _existing_sell_plan_for_lot(
    state_dir: Path,
    *,
    trade_date: str,
    owned_lot_id: str,
) -> TradePlan | None:
    # Every accepted original family participates in same-lot deduplication;
    # admitting its financial evidence must never create a second SELL claim.
    from .book_b_live_lifecycle import load_execution_intents, read_execution_plan
    matches = []
    for raw in load_execution_intents(Path(state_dir)).values():
        plan = read_execution_plan(raw)
        if (
            plan.trade_date == trade_date
            and plan.side.upper() == "SELL"
            and plan.owned_lot_id == owned_lot_id
        ):
            matches.append(plan)
    if len(matches) > 1:
        raise ValueError("LIVE_BOOK_B_SAME_LOT_SELL_INTENT_CONFLICT")
    return matches[0] if matches else None


def _prior_open_sell_for_lot(
    state_dir: Path, *, trade_date: str, owned_lot_id: str,
) -> str | None:
    """Keep an earlier unresolved SELL visible when a fresh lot is assessed."""
    from .book_b_live_lifecycle import load_execution_intents, read_execution_plan
    intents = load_execution_intents(Path(state_dir))
    for plan_id in open_execution_plan_ids(state_dir):
        if plan_id not in intents:
            raise ValueError("LIVE_PLAN_INTENT_MISSING")
        plan = read_execution_plan(intents[plan_id])
        if (plan.side.upper() == 'SELL' and plan.trade_date < trade_date
                and plan.owned_lot_id == owned_lot_id):
            return plan_id
    return None


def _sell_plan(
    lot: BookBLiveOwnedLot,
    status: dict[str, Any],
    *,
    trade_date: str,
    phase: str,
    logical_account_id: str,
    strategy_sha: str,
    current: datetime,
    decision_id: str,
    kol_decision: dict | None = None,
) -> TradePlan:
    reason = str(status.get("sell_reason") or "")
    decision_phase = _AUTHORIZED_PHASES.get(reason)
    if reason not in _AUTHORIZED_REASONS or decision_phase is None:
        raise ValueError("LIVE_SELL_REASON_NOT_AUTHORIZED")
    if reason == "KOL_DISCRETIONARY_EXIT" and not exit_adjustment(kol_decision, lot.code)["triggered"]:
        raise ValueError("LIVE_KOL_EXIT_CURRENT_DECISION_REQUIRED")
    shares = min(int(lot.shares), int(lot.sellable_shares))
    if shares <= 0 or lot.entry_date >= trade_date or status.get("t1_blocked") is True:
        raise ValueError("LIVE_SELL_T1_OR_BROKER_SELLABLE_BLOCKED")
    if status.get("sell_block_reason") or not _continuous_auction(current, trade_date):
        raise ValueError("LIVE_SELL_LIQUIDITY_OR_TIME_BLOCKED")
    observed_raw = status.get("market_guard_observed_at")
    if isinstance(observed_raw, datetime):
        observed = observed_raw
    else:
        try:
            observed = datetime.fromisoformat(
                str(observed_raw or "").replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise ValueError("LIVE_SELL_MARKET_GUARD_TIME_UNPROVEN") from exc
    if observed.tzinfo is None:
        raise ValueError("LIVE_SELL_MARKET_GUARD_TIME_UNPROVEN")
    local_observed = observed.astimezone(ZoneInfo("Asia/Shanghai"))
    guard_status = str(status.get("market_guard_status") or "").strip().lower()
    guard_trading = guard_status in {
        "ok", "t", "trading", "open", "normal", "交易中", "正常"
    } or (guard_status.startswith("t") and guard_status[1:].isdigit())
    age = (
        current.astimezone(timezone.utc) - observed.astimezone(timezone.utc)
    ).total_seconds()
    if (
        local_observed.date().isoformat() != trade_date
        or age < -30
        or age > 300
        or status.get("market_guard_down_price") in (None, "")
        or not guard_trading
    ):
        raise ValueError("LIVE_SELL_MARKET_GUARD_UNPROVEN")
    down_price = float(status["market_guard_down_price"])
    if not math.isfinite(down_price) or down_price <= 0:
        raise ValueError("LIVE_SELL_MARKET_GUARD_UNPROVEN")
    limit_price, price_rule = _sell_limit_price(
        status.get("latest_price"), down_price,
        status.get("best_bid_price") if age <= 30 else None,
        status.get("best_bid_volume") if age <= 30 else None)
    lot_digest = hashlib.sha256(lot.owned_lot_id.encode("utf-8")).hexdigest()[:12]
    return TradePlan(
        plan_id=f"book-b:{trade_date}:{lot.code}:SELL:{lot_digest}",
        strategy_run_id=f"book-b-live-monitor:{trade_date}:{phase}",
        snapshot_ref=f"book_b_live_decisions.jsonl:{decision_id}",
        strategy_sha=strategy_sha,
        trade_date=trade_date,
        book="B",
        logical_account_id=logical_account_id,
        environment="live",
        code=lot.code,
        name=lot.name,
        side="SELL",
        shares=shares,
        limit_price=limit_price,
        basket_price=None,
        market_guard_status=str(status.get("market_guard_status") or "ok"),
        created_at=current,
        recovery_deadline=_china_trade_deadline(trade_date),
        owned_lot_id=lot.owned_lot_id,
        submit_not_before=current,
        price_rule=price_rule,
        market_guard_required=True,
        market_guard_observed_at=observed,
        market_guard_latest_price=float(status.get("latest_price")),
        market_guard_down_price=(
            float(status["market_guard_down_price"])
            if status.get("market_guard_down_price") not in (None, "")
            else None
        ),
        sell_authorized=True,
        sell_reason=reason,
        sell_decision_phase=decision_phase,
        sell_decision_at=current,
        sell_block_reason=str(status.get("sell_block_reason") or "") or None,
    )


def _run_book_b_live_intraday_locked(
    *,
    state_dir: Path,
    trade_date: str,
    phase: str,
    account_snapshot_provider: Callable[[], dict[str, Any]],
    status_provider: Callable[[tuple[BookBLiveOwnedLot, ...]], list[dict[str, Any]]],
    execute: Callable[[TradePlan], ExecutionReceipt],
    now: Callable[[], datetime],
    strategy_sha: str = "unknown",
    freeze_dir: Path | None = None,
    execute_sells: bool = True,
    policy_root: Path | None = None,
    trading_dates_provider: Callable[[datetime], list[str]] | None = None,
    await_sell_results: Callable[[list[TradePlan], list[ExecutionReceipt]], dict] | None = None,
) -> BookBLiveIntradayReceipt:
    """Run one exact-once live lifecycle checkpoint without broker UI logic."""
    normalized_phase = str(phase or "").lower()
    if normalized_phase not in _LIVE_PHASES:
        raise ValueError("LIVE_BOOK_B_INTRADAY_PHASE_INVALID")
    current = now()
    if current.tzinfo is None:
        raise ValueError("LIVE_BOOK_B_NOW_NOT_TZ_AWARE")
    state_root = Path(state_dir)
    if normalized_phase == "eod" and not _eod_settlement_window(current, trade_date):
        raise ValueError("LIVE_BOOK_B_EOD_SETTLEMENT_WINDOW_NOT_OPEN")
    initial_snapshot = account_snapshot_provider() if normalized_phase == "eod" else None
    if initial_snapshot is not None:
        if initial_snapshot.get("schema_version") == "book-b-sellable-only.v1":
            raise ValueError("LIVE_BOOK_B_EOD_FULL_ACCOUNT_REQUIRED")
        if not _eod_settlement_window(_snapshot_observed_at(initial_snapshot), trade_date):
            raise ValueError("LIVE_BOOK_B_EOD_BROKER_SNAPSHOT_PRE_CLOSE")
    reconciled = reconcile_open_book_b_plans(
        state_root,
        trade_date=trade_date,
        execute=execute,
        now=current,
        defer_prior_day_sells=normalized_phase != "eod",
        defer_prior_day_buys=normalized_phase != "eod",
        reconcile_proven_prior_day_sells=normalized_phase == "eod",
        economic_closure_snapshot=initial_snapshot,
    )
    deferred_buys = () if normalized_phase == "eod" else check_monitor_pending_plans(
        state_root, trade_date=trade_date, asof=current,
        # Pending SELLs must not suppress a read-only post-close observation.
        # The settlement writer below independently requires every plan terminal.
        allow_open_sells=True,
        defer_prior_day_buys_for_owned_exit=True,
    )
    phase_now = now()
    if phase_now.tzinfo is None:
        raise ValueError("LIVE_BOOK_B_NOW_NOT_TZ_AWARE")
    if normalized_phase == "closing" and not _closing_discipline_window(
        phase_now, trade_date
    ):
        raise ValueError("LIVE_BOOK_B_CLOSING_DISCIPLINE_WINDOW_NOT_OPEN")
    if normalized_phase == "eod" and not _eod_settlement_window(
        phase_now, trade_date
    ):
        raise ValueError("LIVE_BOOK_B_EOD_SETTLEMENT_WINDOW_NOT_OPEN")
    snapshot = initial_snapshot if initial_snapshot is not None and not reconciled else account_snapshot_provider()
    deferred_buys = () if normalized_phase == "eod" else check_monitor_pending_plans(
        state_root, trade_date=trade_date, asof=now(),
        allow_open_sells=True,
        defer_prior_day_buys_for_owned_exit=True,
    )
    current = now()
    if current.tzinfo is None:
        raise ValueError("LIVE_BOOK_B_NOW_NOT_TZ_AWARE")
    sellable_only = snapshot.get("schema_version") == "book-b-sellable-only.v1"
    if sellable_only and normalized_phase == "eod":
        raise ValueError("LIVE_BOOK_B_EOD_FULL_ACCOUNT_REQUIRED")
    def project(contexts=None):
        if sellable_only:
            return project_book_b_sellable(state_root, snapshot, trade_date=trade_date,
                                           now=current, monitor_context_by_lot=contexts)
        return project_book_b_live_account(state_root, snapshot, trade_date=trade_date,
            now=current, monitor_context_by_lot=contexts,
            allow_accounting_unavailable=normalized_phase != "eod")
    provisional = project()
    if provisional.lots and normalized_phase != "eod" and freeze_dir is None:
        raise ValueError("LIVE_BOOK_B_MONITOR_FREEZE_DIR_REQUIRED")
    deferred_monitor_lots = []
    contexts = {}
    if freeze_dir is not None and provisional.lots and normalized_phase != 'eod':
        try:
            contexts = load_monitor_contexts(Path(freeze_dir), provisional.lots)
        except (OSError, ValueError) as original_error:
            # Preserve the strict source validator. One unavailable old lot's
            # strategy context cannot suppress another independently proved
            # protective exit; the unproved lot acquires no decision authority.
            for lot in provisional.lots:
                try:
                    contexts.update(load_monitor_contexts(Path(freeze_dir), [lot]))
                except (OSError, ValueError) as exc:
                    deferred_monitor_lots.append({'owned_lot_id': lot.owned_lot_id,
                        'code': lot.code, 'reason': str(exc), 'scope': 'strategy_source_unproven'})
            if not contexts:
                raise original_error
    account = project(contexts)
    risk_receipt = None

    def record_risk(*, refresh: bool = False) -> dict | None:
        # Observation only: no calendar/history work may delay a necessary
        # SELL. This is called after handoff (or a proved no-lot checkpoint).
        if policy_root is None or sellable_only:
            return None
        return evaluate_live_risk(state_root, now=now(), account=account,
                                  account_snapshot_provider=account_snapshot_provider if refresh else None,
                                  trading_dates_provider=trading_dates_provider,
                                  receipt_root=Path(policy_root).parent / "account_risk", now_provider=now).as_dict()
    if normalized_phase == "eod":
        current = now()
        if current.tzinfo is None:
            raise ValueError("LIVE_BOOK_B_NOW_NOT_TZ_AWARE")
        if not _eod_settlement_window(current, trade_date):
            raise ValueError("LIVE_BOOK_B_EOD_SETTLEMENT_WINDOW_NOT_OPEN")
        if not _eod_settlement_window(
            _snapshot_observed_at(snapshot), trade_date
        ):
            raise ValueError("LIVE_BOOK_B_EOD_BROKER_SNAPSHOT_PRE_CLOSE")
        try:
            settlement = write_book_b_live_settlement(state_root, account, now=current,
                broker_snapshot=snapshot)
        except ValueError as exc:
            if str(exc) not in {"LIVE_BOOK_B_EOD_OPEN_EXECUTION_RECONCILE_REQUIRED",
                                "LIVE_BOOK_B_SETTLEMENT_ACTUAL_FEES_REQUIRED",
                                "LIVE_BOOK_B_SETTLEMENT_CASH_RECONCILE_REQUIRED"}:
                raise
            from .eod_reconciliation import EodSettlementPending
            review = exc.review if isinstance(exc, EodSettlementPending) else None
            accounting_only = bool(review and not review["active_plan_ids"])
            # The strict writer still refuses settlement. Preserve the fresh
            # projection and exact reconciliation already proved by this run.
            return BookBLiveIntradayReceipt(
                trade_date=trade_date,
                phase=normalized_phase,
                status="observed" if accounting_only else "blocked",
                reason="EOD_RECONCILED_ACCOUNTING_PENDING" if accounting_only else str(exc),
                account=account.as_dict(),
                broker_snapshot=snapshot,
                decisions=(),
                execution_receipts=(),
                reconciliation_receipts=tuple(reconciled),
                deferred_buy_plan_ids=deferred_buys,
                eod_review=review,
            )
        risk_receipt = record_risk()
        return BookBLiveIntradayReceipt(
            trade_date=trade_date,
            phase=normalized_phase,
            status="settled",
            reason="BROKER_RECONCILED_EOD_SETTLED",
            account=account.as_dict(),
            broker_snapshot=snapshot,
            decisions=(),
            execution_receipts=(),
            reconciliation_receipts=tuple(reconciled),
            settlement=settlement,
            risk_receipt=risk_receipt,
            deferred_buy_plan_ids=deferred_buys,
            eod_review=settlement.get("eod_review"),
        )
    if not account.lots:
        risk_receipt = record_risk()
        return BookBLiveIntradayReceipt(
            trade_date=trade_date,
            phase=normalized_phase,
            status="no_action",
            reason="NO_OWNED_BOOK_B_LIVE_LOTS",
            account=account.as_dict(),
            decisions=(),
            execution_receipts=(),
            reconciliation_receipts=tuple(reconciled),
            risk_receipt=risk_receipt,
            deferred_buy_plan_ids=deferred_buys,
        )
    ready_lots = tuple(lot for lot in account.lots if lot.owned_lot_id in contexts)
    statuses = status_provider(ready_lots)
    deferred_buys = check_monitor_pending_plans(
        state_root, trade_date=trade_date, asof=now(),
        allow_open_sells=True,
        defer_prior_day_buys_for_owned_exit=True,
    )
    by_lot = {str(status.get("owned_lot_id") or ""): status for status in statuses}
    if set(by_lot) != {lot.owned_lot_id for lot in ready_lots}:
        raise ValueError("LIVE_BOOK_B_STATUS_COVERAGE_MISMATCH")
    ledger = BookBLiveDecisionLedger(state_root / "book_b_live_decisions.jsonl")
    decisions: list[dict[str, Any]] = []
    receipts: list[ExecutionReceipt] = []
    execution_plans: list[TradePlan] = []
    batch_failure = None
    active_plan = None
    try:
        for lot in account.lots:
            active_plan = None
            if lot.owned_lot_id not in contexts:
                continue
            decision_now = now()
            if decision_now.tzinfo is None:
                raise ValueError("LIVE_BOOK_B_NOW_NOT_TZ_AWARE")
            if normalized_phase == "closing" and not _closing_discipline_window(
                decision_now, trade_date
            ):
                # A prior lot may already have produced a durable decision and
                # terminal execution receipt. Preserve that partial checkpoint
                # instead of replacing its audit trail with a top-level time-gate
                # exception. The expired window still forbids any new decision,
                # intent, prepare, or submit work.
                break
            status = dict(by_lot[lot.owned_lot_id])
            reason = str(status.get("sell_reason") or "") or None
            triggered = status.get("triggered") is True
            # Status providers may request a reason; only this fresh exact-code
            # read grants KOL authority. Ordinary hard/soft exits are independent.
            kol_decision = read_policy(policy_root, decision_now)
            kol_exit = exit_adjustment(kol_decision, lot.code)
            kol_authorized = reason != "KOL_DISCRETIONARY_EXIT" or kol_exit["triggered"]
            authorized_now = bool(
                triggered
                and kol_authorized
                and reason in _AUTHORIZED_REASONS
                and not status.get("sell_block_reason")
                and lot.sellable_shares > 0
                and lot.entry_date < trade_date
                and status.get("t1_blocked") is not True
                and (
                    normalized_phase == "closing"
                    or reason in _INTRADAY_IMMEDIATE_REASONS
                )
            )
            prior_open_sell = _prior_open_sell_for_lot(
                state_root, trade_date=trade_date, owned_lot_id=lot.owned_lot_id
            )
            handoff_block_reason = None
            # Include the quote fields in the identity only when this producer supplies them.
            # Prior decision receipts retain their original bytes and IDs.
            hold_quote = {
                key: status[key]
                for key in ("market_guard_up_price", "market_pct_change")
                if status.get(key) is not None
            }
            decision_id = _sha256(
                {
                    "trade_date": trade_date,
                    "phase": normalized_phase,
                    "owned_lot_id": lot.owned_lot_id,
                    "broker_snapshot_sha256": account.broker_snapshot_sha256,
                    "triggered": triggered,
                    "sell_reason": reason,
                    **hold_quote,
                    "decision_phase": status.get("decision_phase"),
                    "kol_decision_id": kol_decision.get("decision_id"),
                    "kol_decision_sha256": kol_decision.get("decision_sha256"),
                    "kol_policy_status": kol_decision.get("status"),
                    "sell_authorized": authorized_now,
                    "handoff_block_reason": handoff_block_reason,
                    "prior_open_sell_plan_id": prior_open_sell,
                    "best_bid_price": status.get("best_bid_price"),
                    "best_bid_volume": status.get("best_bid_volume"),
                }
            )
            decision = {
                "schema_version": 1,
                "decision_id": decision_id,
                "trade_date": trade_date,
                "phase": normalized_phase,
                "book": "B",
                "environment": "live",
                "logical_account_id": "primary",
                "owned_lot_id": lot.owned_lot_id,
                "code": lot.code,
                "name": lot.name,
                "shares": lot.shares,
                "sellable_shares": lot.sellable_shares,
                "broker_snapshot_sha256": account.broker_snapshot_sha256,
                "triggered": triggered,
                "sell_authorized": authorized_now,
                "handoff_block_reason": handoff_block_reason,
                "prior_open_sell_plan_id": prior_open_sell,
                "sell_reason": reason,
                "decision_phase": status.get("decision_phase"),
                "latest_price": status.get("latest_price"),
                "market_guard_status": status.get("market_guard_status"),
                "market_guard_observed_at": (
                    status["market_guard_observed_at"].isoformat()
                    if isinstance(status.get("market_guard_observed_at"), datetime)
                    else status.get("market_guard_observed_at")
                ),
                "market_guard_down_price": status.get("market_guard_down_price"),
                **hold_quote,
                "best_bid_price": status.get("best_bid_price"),
                "best_bid_volume": status.get("best_bid_volume"),
                "dd_pct": status.get("dd_pct"),
                "net_ret_pct": status.get("net_ret_pct"),
                "strong_hold_reason": status.get("strong_hold_reason"),
                "deferred_sell_reason": status.get("deferred_sell_reason"),
                "sell_block_reason": status.get("sell_block_reason"),
                "kol_decision_id": kol_decision.get("decision_id"),
                "kol_decision_sha256": kol_decision.get("decision_sha256"),
                "kol_policy_status": kol_decision.get("status"),
                "kol_exit_currently_valid": kol_exit["triggered"],
            }
            decisions.append(ledger.append(decision))
            if not authorized_now or not execute_sells:
                continue
            if not _continuous_auction(decision_now, trade_date):
                continue
            existing = _existing_sell_plan_for_lot(
                state_root, trade_date=trade_date, owned_lot_id=lot.owned_lot_id
            )
            if existing is None:
                plan = _sell_plan(
                    lot,
                    status,
                    trade_date=trade_date,
                    phase=normalized_phase,
                    logical_account_id="primary",
                    strategy_sha=strategy_sha,
                    current=decision_now,
                    decision_id=decision_id,
                    kol_decision=kol_decision,
                )
                plan = bind_durable_live_plan_intents(
                    state_root,
                    [plan],
                )[0]
                audit: dict[str, Any] = {}
                if prior_open_sell:
                    audit = {
                        "prior_open_sell_plan_id": prior_open_sell,
                        "broker_snapshot_sha256": account.broker_snapshot_sha256,
                    }
                if reason == "KOL_DISCRETIONARY_EXIT":
                    audit.update({
                        "decision_ledger_id": decision_id,
                        "decision_id": kol_decision["decision_id"],
                        "decision_sha256": kol_decision["decision_sha256"],
                        "owned_lot_id": lot.owned_lot_id,
                        "broker_snapshot_sha256": account.broker_snapshot_sha256,
                    })
                if audit:
                    bind_plan_audit(state_root, plan, audit)
            else:
                plan = existing
            handoff_now = now()
            if (not _continuous_auction(handoff_now, trade_date)
                    or (normalized_phase == "closing" and not _closing_discipline_window(handoff_now, trade_date))
                    or plan.guard_reason(now=handoff_now)):
                continue
            if plan.sell_reason == "KOL_DISCRETIONARY_EXIT":
                latest = read_policy(policy_root, handoff_now)
                if not exit_adjustment(latest, plan.code)["triggered"]:
                    continue
            active_plan = plan
            receipt = execute(plan)
            execution_plans.append(plan)
            receipts.append(receipt)
    except Exception as exc:
        if active_plan is not None:
            from .trading_execution import ExecutionStore
            store = ExecutionStore(state_root / "events.jsonl")
            try:
                recovered = store.current(active_plan.plan_id)
                if (recovered is not None and recovered.plan_hash == active_plan.plan_hash
                        and recovered.submit_claim_id):
                    execution_plans.append(active_plan)
                    receipts.append(recovered)
            except (ValueError, OSError):
                # Do not manufacture a receipt from an unproved claim.
                pass
        if not receipts:
            raise
        # Earlier claimed orders remain owned by this checkpoint even when a
        # later lot's guard/port fails. Read those exact claims to the deadline.
        batch_failure = type(exc).__name__
    order_wait = await_sell_results(execution_plans, receipts) if receipts and await_sell_results else None
    from .morning_order_wait import TERMINAL
    pending = any(row.state not in TERMINAL for row in receipts)
    status_name = ("pending" if pending else "executed") if receipts else "observed"
    if batch_failure:
        status_name = "blocked"
    reason_name = ("SELL_TERMINAL_UNPROVEN" if pending else "SELL_TERMINAL_READBACK") if receipts else "NO_NEW_LIVE_SELL_HANDOFF"
    if batch_failure:
        reason_name = "SELL_BATCH_FAILED:" + batch_failure
    try:
        risk_receipt = record_risk(refresh=any(item.filled_shares > 0 for item in receipts))
    except Exception as exc:
        # Completed submissions/observations survive a failed supporting NAV read.
        risk_receipt = {"status": "unavailable", "reason": type(exc).__name__}

    return BookBLiveIntradayReceipt(
        trade_date=trade_date,
        phase=normalized_phase,
        status=status_name,
        reason=reason_name,
        account=account.as_dict(),
        decisions=tuple(decisions),
        execution_receipts=tuple(row.as_dict() for row in receipts),
        order_wait=order_wait,
        batch_failure=batch_failure,
        broker_snapshot=snapshot,
        reconciliation_receipts=tuple(reconciled),
        risk_receipt=risk_receipt,
        deferred_buy_plan_ids=deferred_buys,
        deferred_monitor_lots=tuple(deferred_monitor_lots),
    )


def run_book_b_live_intraday(
    *,
    state_dir: Path,
    trade_date: str,
    phase: str,
    account_snapshot_provider: Callable[[], dict[str, Any]],
    status_provider: Callable[[tuple[BookBLiveOwnedLot, ...]], list[dict[str, Any]]],
    execute: Callable[[TradePlan], ExecutionReceipt],
    now: Callable[[], datetime],
    strategy_sha: str = "unknown",
    freeze_dir: Path | None = None,
    execute_sells: bool = True,
    policy_root: Path | None = None,
    trading_dates_provider: Callable[[datetime], list[str]] | None = None,
    await_sell_results: Callable[[list[TradePlan], list[ExecutionReceipt]], dict] | None = None,
) -> BookBLiveIntradayReceipt:
    """Run one checkpoint under a process-wide lifecycle writer fence."""
    with _checkpoint_lock(Path(state_dir)):
        return _run_book_b_live_intraday_locked(
            state_dir=state_dir,
            trade_date=trade_date,
            phase=phase,
            account_snapshot_provider=account_snapshot_provider,
            status_provider=status_provider,
            execute=execute,
            now=now,
            strategy_sha=strategy_sha,
            freeze_dir=freeze_dir,
            execute_sells=execute_sells,
            policy_root=policy_root,
            trading_dates_provider=trading_dates_provider,
            await_sell_results=await_sell_results,
        )


__all__ = [
    "BookBLiveDecisionLedger",
    "BookBLiveIntradayReceipt",
    "load_monitor_contexts",
    "run_book_b_live_intraday",
]
