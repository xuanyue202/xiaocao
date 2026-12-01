"""Founder Securities native-app broker adapter.

The native route is deliberately App-only: local Accessibility performs the
bounded order action and local Vision OCR reads positions, funds, orders and
trades from the same account-bound Founder window.  Durable authorization and
exact-once claims remain in :mod:`trading_execution`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .history_query_evidence import history_query_evidence

from .foundersc_native_ax import (
    FounderscNativeAXClient,
    FounderscNativeAXError,
    FounderscNativePreSecretError,
)
from .foundersc_session import app_session, serialized_app_operation
from .trading_execution import (
    BrokerAdapter,
    BrokerCapability,
    BrokerReceipt,
    BrokerStatus,
    TradePlan,
)


NATIVE_APP_ROUTE = "native-app"
NATIVE_ORDER_ROUTE_NOT_PROMOTED = "NATIVE_AX_ORDER_ROUTE_NOT_PROMOTED"
NATIVE_ORDER_ADAPTER_PROMOTED = True
NATIVE_HELPER_MIN_VERSION = 8
NATIVE_CANCEL_HELPER_MIN_VERSION = 8
NATIVE_BUY_FEE_RATE = Decimal(".0001")
_ACCOUNT_FINGERPRINT_PATTERN = re.compile(r"\d{3}\*{6}\d{3}")
_ORDER_WORKING_STATUSES = frozenset(
    {"未报", "待报", "正报", "已报", "未成交", "已确认", "已申报"}
)
_ORDER_CANCELLED_STATUSES = frozenset({"已撤"})
_ORDER_FILLED_STATUSES = frozenset({"已成", "全成", "全部成交"})
_ORDER_PARTIAL_STATUSES = frozenset({"部成", "部分成交", "部成待撤"})
_ORDER_REJECTED_STATUSES = frozenset(
    {"废单", "已废", "拒单", "已拒绝", "委托失败", "无效委托"}
)
_READ_ONLY_SNAPSHOT_RETRYABLE_CODES = frozenset(
    {
        "NATIVE_BUY_QUERY_STRUCTURE_UNPROVEN",
        "NATIVE_BUY_QUERY_ROWS_UNPROVEN",
        "NATIVE_BUY_QUERY_CELL_UNPROVEN",
        "NATIVE_BUY_QUERY_TIME_UNPROVEN",
        "NATIVE_BUY_QUERY_STALE",
        "LIVE_ACCOUNT_SNAPSHOT_SUMMARY_UNPROVEN",
        "LIVE_ACCOUNT_SNAPSHOT_VALUES_INVALID",
        "LIVE_ACCOUNT_SNAPSHOT_ASSET_EQUATION_FAILED",
        "LIVE_ACCOUNT_SNAPSHOT_AVAILABLE_EXCEEDS_BALANCE",
        "LIVE_ACCOUNT_SNAPSHOT_BALANCE_EXCEEDS_AVAILABLE",
        "LIVE_ACCOUNT_SNAPSHOT_WITHDRAWABLE_EXCEEDS_AVAILABLE",
        "LIVE_ACCOUNT_SNAPSHOT_WITHDRAWABLE_EXCEEDS_BALANCE",
        "LIVE_ACCOUNT_SNAPSHOT_AVAILABLE_CASH_SELL_UNPROVEN",
        "LIVE_ACCOUNT_SNAPSHOT_AVAILABLE_CASH_BUY_UNPROVEN",
        "LIVE_ACCOUNT_SNAPSHOT_POSITION_SUM_FAILED",
        "LIVE_ALLOCATION_SUMMARY_UNPROVEN",
        "LIVE_ALLOCATION_VALUES_INVALID",
        "LIVE_ALLOCATION_ASSET_EQUATION_FAILED",
        "LIVE_ALLOCATION_AVAILABLE_EXCEEDS_BALANCE",
        "LIVE_ALLOCATION_WITHDRAWABLE_EXCEEDS_AVAILABLE",
        "LIVE_ALLOCATION_POSITION_SUM_FAILED",
        "LIVE_ALLOCATION_OBSERVED_AT_UNPROVEN",
        "LIVE_ALLOCATION_RECEIPT_STALE",
        "NATIVE_ORDER_TRADE_ZERO_FILL_CROSSCHECK_FAILED",
    }
)


def _parse_timestamp(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _decimal(value: object, *, field: str, blank_zero: bool = False) -> Decimal:
    text = _normalize_decimal_text(str(value or "").strip(), field=field)
    if blank_zero and not text:
        return Decimal("0")
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
        raise FounderscNativeAXError(f"NATIVE_QUERY_{field}_MALFORMED")
    try:
        parsed = Decimal(text)
    except InvalidOperation as exc:
        raise FounderscNativeAXError(f"NATIVE_QUERY_{field}_MALFORMED") from exc
    if not parsed.is_finite():
        raise FounderscNativeAXError(f"NATIVE_QUERY_{field}_MALFORMED")
    return parsed


def _asset_equation_cash_field(
    *,
    total_assets: Decimal,
    securities: Decimal,
    balance: Decimal,
    available: Decimal,
    withdrawable: Decimal,
    reason_prefix: str,
) -> str:
    """Bind total assets to the broker cash field that exactly closes it.

    Founder normally closes assets with cash balance. After a same-day fill,
    unsettled proceeds or execution-cost reservations can instead make ``可用``
    the exact asset-bearing cash field. Both branches remain exact and retain
    a direction-sensitive strict withdrawable-cash ordering; the caller must
    separately prove the corresponding same-day trade direction.
    """
    balance_closes = balance + securities == total_assets
    available_closes = available + securities == total_assets
    if balance_closes:
        if available > balance:
            raise FounderscNativeAXError(
                f"{reason_prefix}_AVAILABLE_EXCEEDS_BALANCE"
            )
        if withdrawable > available:
            raise FounderscNativeAXError(
                f"{reason_prefix}_WITHDRAWABLE_EXCEEDS_AVAILABLE"
            )
        return "cash_balance"
    if available_closes:
        if available > balance:
            if withdrawable > balance:
                raise FounderscNativeAXError(
                    f"{reason_prefix}_WITHDRAWABLE_EXCEEDS_BALANCE"
                )
        elif withdrawable > available:
            raise FounderscNativeAXError(
                f"{reason_prefix}_WITHDRAWABLE_EXCEEDS_AVAILABLE"
            )
        return "available_cash"
    raise FounderscNativeAXError(f"{reason_prefix}_ASSET_EQUATION_FAILED")


def _normalize_decimal_text(text: str, *, field: str) -> str:
    """Normalize Founder/Vision locale separators without losing decimals.

    Founder normally renders decimal points, but Vision can return the same
    glyph as a comma (for example ``17,3900`` for an order price).  A blind
    comma removal turns that price into ``173900`` and makes an exact broker
    row invisible to recovery.  Thousands separators remain supported.
    """
    compact = text.replace(" ", "").replace("\u00a0", "")
    if "," not in compact:
        return compact
    if "." in compact:
        if compact.rfind(",") > compact.rfind("."):
            if re.fullmatch(r"[+-]?[0-9]{1,3}(?:\.[0-9]{3})+,[0-9]+", compact) is None:
                return compact
            integer, fraction = compact.rsplit(",", 1)
            if not fraction.isdigit():
                return compact
            return integer.replace(".", "").replace(",", "") + "." + fraction
        if re.fullmatch(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+\.[0-9]+", compact) is None:
            return compact
        return compact.replace(",", "")

    parts = compact.split(",")
    if len(parts) == 2:
        left, right = parts
        left_digits = left.lstrip("+-")
        if not left_digits.isdigit() or not right.isdigit() or not right:
            return compact
        decimal_field = any(
            token in field.upper()
            for token in ("PRICE", "RATE", "RATIO", "PCT", "COST")
        )
        if decimal_field or len(right) != 3 or left_digits == "0":
            return f"{left}.{right}"
        return left + right

    if all(part.isdigit() and len(part) == 3 for part in parts[1:]):
        return "".join(parts)
    if (
        parts[0].lstrip("+-").isdigit()
        and all(part.isdigit() and len(part) == 3 for part in parts[1:-1])
        and parts[-1].isdigit()
        and len(parts[-1]) != 3
    ):
        return "".join(parts[:-1]) + "." + parts[-1]
    return compact


def _integer(value: object, *, field: str, blank_zero: bool = False) -> int:
    number = _decimal(value, field=field, blank_zero=blank_zero)
    integral = number.to_integral_value()
    if number != integral:
        raise FounderscNativeAXError(f"NATIVE_QUERY_{field}_NOT_INTEGER")
    return int(integral)


def _code(value: object) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{6}", text) is None:
        raise FounderscNativeAXError("NATIVE_QUERY_SECURITY_CODE_MALFORMED")
    return text


def _side(value: object) -> str:
    text = str(value or "").strip().upper()
    if text in {"买入", "买", "BUY", "B"}:
        return "BUY"
    if text in {"卖出", "卖", "SELL", "S"}:
        return "SELL"
    raise FounderscNativeAXError("NATIVE_QUERY_SIDE_MALFORMED")


def _status(value: object) -> BrokerStatus:
    text = str(value or "").strip()
    if not text:
        raise FounderscNativeAXError("NATIVE_QUERY_ORDER_STATUS_MALFORMED")
    if text in _ORDER_CANCELLED_STATUSES:
        return BrokerStatus.CANCELLED
    if text in _ORDER_REJECTED_STATUSES:
        return BrokerStatus.REJECTED
    if text in _ORDER_FILLED_STATUSES:
        return BrokerStatus.FILLED
    if text in _ORDER_PARTIAL_STATUSES:
        return BrokerStatus.PARTIAL
    if text in _ORDER_WORKING_STATUSES:
        return BrokerStatus.ACCEPTED
    return BrokerStatus.UNKNOWN


def _is_cancel_trade_row(row: dict[str, Any]) -> bool:
    return "撤" in str(row.get("成交类型") or "").strip()


def _same_day_sell_fill_proven(rows: list[dict[str, Any]]) -> bool:
    return any(
        not _is_cancel_trade_row(row)
        and _side(row.get("买卖标志")) == "SELL"
        and _integer(row.get("成交数量"), field="TRADE_QUANTITY") > 0
        and _decimal(row.get("成交价格"), field="TRADE_PRICE") > 0
        for row in rows
    )


def _same_day_buy_fill_proven(rows: list[dict[str, Any]]) -> bool:
    return any(
        not _is_cancel_trade_row(row)
        and _side(row.get("买卖标志")) == "BUY"
        and _integer(row.get("成交数量"), field="TRADE_QUANTITY") > 0
        and _decimal(row.get("成交价格"), field="TRADE_PRICE") > 0
        for row in rows
    )


def pending_buy_reservation_evidence(
    rows: list[dict[str, Any]], *, balance: Decimal, available: Decimal,
) -> dict[str, Any] | None:
    """Explain a conservative cash reduction with current working BUY rows.

The APP reserves order principal plus charges before a fill exists. We cannot
derive its fee schedule from one example, so preserve the reported difference
and the separately proven principal. Neither amount creates a fill or NAV.
The caller still requires the exact asset equation and cash ordering.
"""
    if balance <= available:
        return None
    principal = Decimal(0)
    identities = []
    for row in rows:
        status = _status(row.get("状态说明"))
        if status == BrokerStatus.UNKNOWN:
            return None
        if status not in {BrokerStatus.ACCEPTED, BrokerStatus.PARTIAL}:
            continue
        if _side(row.get("买卖标志")) != "BUY":
            continue
        quantity = _integer(row.get("委托数量"), field="ORDER_QUANTITY")
        filled = _integer(row.get("成交数量"), field="FILLED_QUANTITY", blank_zero=True)
        price = _decimal(row.get("委托价格"), field="ORDER_PRICE")
        order_id = str(row.get("委托编号") or "")
        if (not re.fullmatch(r"\d+", order_id) or order_id in identities
                or not 0 <= filled < quantity or price <= 0):
            return None
        identities.append(order_id)
        principal += price * (quantity - filled)
    reduction = balance - available
    if not identities or principal <= 0 or principal > reduction:
        return None
    return {"kind": "pending_buy_reservation", "order_ids": sorted(identities),
            "unfilled_limit_notional": str(principal),
            "reported_cash_reduction": str(reduction),
            "unallocated_reservation": str(reduction - principal)}


class FounderscNativeAXBrokerAdapter(BrokerAdapter):
    """Exact-account, exact-order adapter for the Founder desktop App."""

    route = NATIVE_APP_ROUTE

    @staticmethod
    def session():
        """Execution owns this lease across probe, prepare, claim and submit."""
        return app_session()

    def __init__(
        self,
        *,
        native: FounderscNativeAXClient,
        expected_fund_account_fingerprint: str,
        reconcile_delays: tuple[float, ...] = (0.0, 0.25, 0.75, 1.5),
        snapshot_read_delays: tuple[float, ...] = (0.0, 0.25, 0.75),
        scoped_buy_preflight: bool = False,
        scoped_sell_preflight: bool = False,
        credential_health_path: Path | None = None,
        clock: Callable[[], datetime] | None = None,
        buying_codes_provider: Callable[[], set[str]] | None = None,
    ) -> None:
        expected = str(expected_fund_account_fingerprint or "").strip()
        if _ACCOUNT_FINGERPRINT_PATTERN.fullmatch(expected) is None:
            raise ValueError("Founder fund-account fingerprint is required")
        self.buying_codes_provider = buying_codes_provider
        self._clock = clock or (lambda: datetime.now(ZoneInfo("Asia/Shanghai")))
        self.scoped_buy_preflight = scoped_buy_preflight
        self.scoped_sell_preflight = scoped_sell_preflight
        self.native = native
        self.expected_fund_account_fingerprint = expected
        self.reconcile_delays = tuple(max(0.0, float(item)) for item in reconcile_delays)
        self.snapshot_read_delays = tuple(
            max(0.0, float(item)) for item in snapshot_read_delays
        )
        self.last_query_readbacks: dict[str, dict[str, Any]] = {}
        self.last_normalized_history_readbacks: dict[str, dict[str, Any]] = {}
        self._prepared: dict[str, dict[str, Any]] = {}
        self._prepared_cancels: dict[str, dict[str, Any]] = {}
        self._submission_batch: dict[str, Any] | None = None
        self.credential_health_path = credential_health_path
        self.credential_health: dict[str, Any] = {}

    def _save_credential_health(self, health: dict[str, Any]) -> None:
        self.credential_health = health
        if self.credential_health_path is None:
            return
        path = self.credential_health_path
        self._write_credential_health(path, health)
        attempt_id = health.get("attempt_id")
        if isinstance(attempt_id, str) and re.fullmatch(r"[0-9a-f]{32}", attempt_id):
            # One bounded receipt per attempt; stage updates do not produce a
            # polling log storm. Keep earlier attempts when latest is replaced.
            self._write_credential_health(path.parent / (path.stem + "-attempts") / (attempt_id + ".json"), health)

    @staticmethod
    def _write_credential_health(path: Path, health: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(health, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @staticmethod
    def _sanitized_unlock_evidence(payload: dict[str, Any]) -> dict[str, Any]:
        evidence = payload.get("unlock_evidence")
        if not isinstance(evidence, dict):
            return {}
        safe: dict[str, Any] = {}
        identifier = evidence.get("attempt_id")
        if isinstance(identifier, str) and re.fullmatch(r"[0-9a-f-]{36}", identifier):
            safe["helper_attempt_id"] = identifier
        phases = {"preflight", "overlay_check", "focus_target", "stdin_receive", "keyboard_guard",
            "clear_field", "set_field", "preconfirm_readback", "confirm_once", "readiness_readback",
            "target_changed_field_erased", "target_changed_erasure_unproven", "ready", "readiness_unproven"}
        if evidence.get("stage") in phases:
            safe["stage"] = evidence["stage"]
        for key in ("focus_polls", "readiness_polls", "total_ms"):
            value = evidence.get(key)
            if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1_000_000:
                safe[key] = value
        safe["snapshots"] = []
        snapshots = evidence.get("snapshots")
        for row in (snapshots if isinstance(snapshots, list) else [])[:4]:
            if not isinstance(row, dict) or row.get("phase") not in {"preflight", "preconfirm", "readiness"}:
                continue
            snapshot: dict[str, Any] = {"phase": row["phase"]}
            for key in ("app_active", "secure_field_focused", "account_bound"):
                if type(row.get(key)) is bool:
                    snapshot[key] = row[key]
            if row.get("surface_state") in {"authentication_required", "query_only", "trade_ready", "incomplete"}:
                snapshot["surface_state"] = row["surface_state"]
            for key in ("elapsed_ms", "window_count"):
                value = row.get(key)
                if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1_000_000:
                    snapshot[key] = value
            for key in ("window_bounds", "secure_field_bounds"):
                box = row.get(key)
                if isinstance(box, dict) and set(box) == {"x", "y", "width", "height"} and all(
                    type(v) in (int, float) and math.isfinite(v) and abs(v) <= 100_000 for v in box.values()):
                    snapshot[key] = box
            safe["snapshots"].append(snapshot)
        return safe

    def _previous_credential_health(self) -> dict[str, Any]:
        if self.credential_health_path is not None and self.credential_health_path.exists():
            try:
                health = json.loads(self.credential_health_path.read_text())
                if health.get("trade_account_fingerprint") != self.expected_fund_account_fingerprint:
                    raise ValueError("account binding")
                self.credential_health = health
            except (OSError, ValueError, AttributeError) as exc:
                raise FounderscNativeAXError("NATIVE_AX_CREDENTIAL_HEALTH_UNPROVEN") from exc
        return self.credential_health

    @contextmanager
    def submission_batch(self, plans: list[TradePlan]):
        """One short BUY reservation under the caller's account writer fence.

        Only the first submission pass may use these observations. Fill polling,
        recovery, SELL and cancellation always use current native tables.
        """
        with self.session():
            if self._submission_batch is not None:
                raise ValueError("NATIVE_BATCH_NESTED")
            if not plans:
                yield
                return
            if (len(plans) > 5 or any(p.side.upper() != "BUY" or p.environment != "live" for p in plans)
                    or len({p.logical_account_id for p in plans}) != 1
                    or len({p.plan_id for p in plans}) != len(plans)
                    or len({(p.code, p.side, p.shares, p.limit_price) for p in plans}) != len(plans)):
                raise ValueError("NATIVE_BATCH_SCOPE_INVALID")
            dialogs = self.native.check_dialogs(
                expected_fingerprint=self.expected_fund_account_fingerprint
            ).as_dict()
            if dialogs.get("status") != "dialogs_clear":
                raise FounderscNativeAXError("NATIVE_BATCH_DIALOGS_UNPROVEN")
            codes = {p.code.split(".")[0] for p in plans}
            if self.buying_codes_provider is not None:
                codes.update(c.split('.')[0] for c in self.buying_codes_provider())
            capability = (self.probe(plans[0], buy_codes=codes)
                          if self.scoped_buy_preflight else self.probe(plans[0]))
            if not capability.ready or not capability.supports_submit:
                raise ValueError("NATIVE_BATCH_PREFLIGHT_UNPROVEN")
            positions = self.last_query_readbacks["positions"]
            orders = self.last_query_readbacks["today-orders"]
            available = _decimal(positions["summary_values"]["可用"], field="AVAILABLE_CASH")
            if sum(Decimal(str(p.limit_price)) * p.shares *
                   (1+NATIVE_BUY_FEE_RATE) for p in plans) > available:
                raise ValueError("NATIVE_BATCH_CASH_RESERVATION_EXCEEDED")
            self._submission_batch = {
                "plans": {p.plan_id: p.plan_hash for p in plans},
                "capability": capability, "positions": positions, "orders": orders,
                "order_ids": {str(row["委托编号"]).strip() for row in orders["rows"]},
                "used": set(), "expires": time.monotonic() + 60.0,
                "available_cash": available,
                "plan_objects": tuple(plans),
            }
            try:
                yield
            finally:
                self._submission_batch = None
                for plan in plans:
                    self._prepared.pop(plan.plan_id, None)

    def submission_buy_snapshot(self, *, trade_date: str) -> dict | None:
        """Read the active batch's proved capture without navigating again."""
        if self._submission_batch is None:
            return None
        if self._submission_batch['used'] or time.monotonic() >= self._submission_batch['expires']:
            raise FounderscNativeAXError('NATIVE_BATCH_SNAPSHOT_ALREADY_CONSUMED_OR_EXPIRED')
        return self._buy_snapshot(self._submission_batch['positions'], trade_date=trade_date)

    def _batch_for(self, plan: TradePlan) -> dict[str, Any] | None:
        batch = self._submission_batch
        if batch is not None and (
            batch["plans"].get(plan.plan_id) != plan.plan_hash
            or time.monotonic() >= batch["expires"]
        ):
            raise FounderscNativeAXError("NATIVE_BATCH_SCOPE_EXPIRED_OR_MISMATCH")
        return batch

    @serialized_app_operation
    def capital_action_proof(self, plan: TradePlan, *, now: datetime,
                             action: str = "submit", previous: dict | None = None) -> dict:
        """Fresh account proof reused only within this exact plan/batch stack.

        A prepare has already filled the native form: never navigate away from
        it to refresh cash. Expired evidence denies that submit instead.
        """
        from .book_b_capital import digest
        batch = self._batch_for(plan) if action == "submit" else None
        cached = getattr(self, "_capital_snapshots", {})
        if batch is not None:
            positions = batch["positions"]
            available = batch["available_cash"] - sum(
                Decimal(str(p.limit_price)) * p.shares * (1+NATIVE_BUY_FEE_RATE)
                for p in batch["plan_objects"] if p.plan_id in batch["used"])
        else:
            snapshot = cached.get(plan.plan_hash)
            if snapshot is None:
                if plan.plan_id in self._prepared:
                    raise ValueError("DYNAMIC_CAPITAL_PREPARED_PROOF_MISSING")
                reader = (self.read_sellable_snapshot if self.scoped_sell_preflight and plan.side == "SELL"
                          else self.read_buy_preflight_snapshot)
                snapshot = reader(trade_date=plan.trade_date, owned_codes={plan.code.split(".")[0]})
                cached[plan.plan_hash] = snapshot
                self._capital_snapshots = cached
            positions = snapshot["positions"]
            available = (None if snapshot["available_cash"] is None else Decimal(str(snapshot["available_cash"])))
        observed = datetime.fromisoformat(positions["observed_at"])
        if observed.tzinfo is None or not -30 <= (now-observed).total_seconds() <= 60:
            raise ValueError("DYNAMIC_CAPITAL_PROOF_EXPIRED")
        row = self._position_for(plan, positions["rows"])
        proof = {"source": "foundersc_native_app", "account_binding": "proven",
            "logical_account_id": plan.logical_account_id,
            "fund_account_binding_sha256": hashlib.sha256(self.expected_fund_account_fingerprint.encode()).hexdigest(),
            "plan_hash": plan.plan_hash, "side": plan.side, "code": plan.code,
            "action": action, "notional": plan.notional, "shares": plan.shares,
            "fee_rate": float(NATIVE_BUY_FEE_RATE), "available_cash": None if available is None else float(available),
            "sellable_shares": _integer(row["可卖数量"], field="SELLABLE_QUANTITY") if row else 0,
            "observed_at": positions["observed_at"]}
        if action == "cancel":
            proof.update(order_mapping_proven=bool(previous and previous.get("receipt_mapping") is True
                and previous.get("account_binding") == "proven"),
                broker_order_id=(previous or {}).get("broker_order_id"))
        proof["proof_sha256"] = digest(proof)
        return proof

    @staticmethod
    def _read_error_code(exc: FounderscNativeAXError) -> str:
        return str(exc).split(":", 1)[0]

    def _failed_read_evidence(self, exc: Exception | None, *, include_history_captures: bool = False) -> dict[str, Any]:
        """Keep account-bound, redacted readbacks without arbitrary exception text."""
        return {
            "native_read_error": (
                self._read_error_code(exc)
                if isinstance(exc, FounderscNativeAXError)
                else type(exc).__name__ if exc else "Unproven"
            ),
            "failed_native_readbacks": {
                kind: {key: value for key, value in readback.items() if key != "rows"}
                for kind, readback in self.last_query_readbacks.items()
            },
            # Keep cells within the execution store's evidence depth limit.
            "failed_native_rows": [
                {**row, "query_kind": kind}
                for kind, readback in self.last_query_readbacks.items()
                if isinstance(readback.get("rows"), list)
                for row in readback.get("rows", []) if isinstance(row, dict)
            ],
            "history_capture_documents": [
                {"schema_version": "native-history-capture.v1", "kind": kind,
                 "observed_at": readback.get("observed_at"),
                 "native_readback": readback,
                 "normalized_readback": self.last_normalized_history_readbacks.get(kind),
                 "normalization_available": kind in self.last_normalized_history_readbacks}
                for kind, readback in self.last_query_readbacks.items()
                if include_history_captures and kind in {"history-orders", "history-trades"}
            ],
        }

    @classmethod
    def _retryable_read_error(cls, exc: FounderscNativeAXError) -> bool:
        code = cls._read_error_code(exc)
        if code.endswith((
            "_ACCOUNT_UNPROVEN", "_ACCOUNT_MISMATCH",
            "_ACCOUNT_BINDING_UNPROVEN", "_DATE_MISMATCH",
        )):
            return False
        return bool(
            code in _READ_ONLY_SNAPSHOT_RETRYABLE_CODES
            or (
                code.startswith("LIVE_ACCOUNT_SNAPSHOT_")
                and code.endswith(("_TIME_UNPROVEN", "_STALE"))
            )
            or (
                code.startswith("NATIVE_QUERY_")
                and code.endswith(("_UNPROVEN", "_MALFORMED"))
            )
        )

    def _bounded_read_recovery(
        self,
        read_once: Callable[[], dict[str, Any]],
        *,
        reset_query_surface: Callable[[], bool] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Retry only native reads after transient evidence/invariant failures."""
        delays = self.snapshot_read_delays or (0.0,)
        failure_codes: list[str] = []
        surface_resets = 0
        surface_reset_failure_codes: list[str] = []
        for attempt, delay in enumerate(delays, 1):
            if delay:
                time.sleep(delay)
            try:
                payload = read_once()
            except FounderscNativeAXError as exc:
                if not self._retryable_read_error(exc):
                    raise
                failure_codes.append(self._read_error_code(exc))
                if attempt == len(delays):
                    raise FounderscNativeAXError(
                        f"{failure_codes[-1]}:READ_ONLY_RECOVERY_EXHAUSTED:"
                        f"attempts={attempt}"
                    ) from exc
                if reset_query_surface is not None:
                    try:
                        reset_succeeded = reset_query_surface()
                    except FounderscNativeAXError as reset_exc:
                        if str(reset_exc) != "NATIVE_AX_COMMAND_TIMEOUT":
                            raise
                        reset_succeeded = False
                        reset_failure = "NATIVE_QUERY_RESET_SURFACE_TIMEOUT"
                    else:
                        reset_failure = "NATIVE_QUERY_RESET_SURFACE_UNPROVEN"
                    if reset_succeeded:
                        surface_resets += 1
                    else:
                        surface_reset_failure_codes.append(reset_failure)
                continue
            recovery = {
                "actions": "native_readback_only",
                "attempts": attempt,
                "failure_codes": failure_codes,
                "recovered": bool(failure_codes),
            }
            if surface_resets:
                recovery["surface_resets"] = surface_resets
            if surface_reset_failure_codes:
                recovery["surface_reset_failure_codes"] = (
                    surface_reset_failure_codes
                )
            return payload, recovery
        raise AssertionError("unreachable read recovery state")

    def _reset_query_surface_for_read_retry(self) -> bool:
        """Break sticky OCR state and recover one mid-read five-minute lock."""
        ready = self.ensure_native_ready(unlock_once=True)
        if str(ready.get("surface_state") or "") == "trade_ready":
            return True
        payload = self.native.open_order_surface(
            side="BUY",
            expected_fingerprint=self.expected_fund_account_fingerprint,
        ).as_dict()
        return bool(
            str(payload.get("status") or "")
            in {"order_surface_opened", "order_surface_ready"}
            and str(payload.get("surface_state") or "") == "trade_ready"
            and self._account_bound(payload)
        )

    def _account_bound(self, payload: dict[str, Any]) -> bool:
        return bool(
            payload.get("app_running") is True
            and payload.get("accessibility_trusted") is True
            and payload.get("screen_locked") is False
            and payload.get("trade_account_fingerprint_count") == 1
            and str(payload.get("trade_account_fingerprint") or "")
            == self.expected_fund_account_fingerprint
        )

    def _unlock_readiness_proven(self, payload: dict[str, Any]) -> bool:
        return (self._account_bound(payload)
            and payload.get("surface_state") in {"trade_ready", "query_only"}
            and type(payload.get("secure_field_count")) is int
            and payload["secure_field_count"] == 0
            and payload.get("unlock_failure_category") is None)

    @serialized_app_operation
    def ensure_native_ready(
        self,
        *,
        require_order_capability: bool = False,
        unlock_once: bool = False,
        side: str = "BUY",
    ) -> dict[str, Any]:
        payload = self.native.probe(table_audit=True).as_dict()
        surface = str(payload.get("surface_state") or payload.get("status") or "")
        if surface in {"client_login_required", "app_absent"}:
            # A fresh adapter must recover the previous process's attempt fence
            # before emitting a route that can authorize another login action.
            prior = self._previous_credential_health()
            if prior and prior.get("state") not in {
                "attempt_claimed", "unproven_no_retry", "not_attempted",
                "not_checked_session_already_ready", "verified_by_single_unlock",
                "verified_by_account_bound_readback",
            }:
                raise FounderscNativeAXError("NATIVE_AX_CREDENTIAL_HEALTH_UNPROVEN")
        credential_health = {
            "trade_account_fingerprint": self.expected_fund_account_fingerprint,
            "state": "not_checked_session_already_ready",
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        if unlock_once and surface == "authentication_required":
            from .bounded_readback import active
            if active():
                raise FounderscNativeAXError("ORIGINAL_READBACK_AUTHENTICATION_REQUIRED_NO_ATTEMPT")
            prior = self._previous_credential_health()
            if prior.get("state") in {"attempt_claimed", "unproven_no_retry"}:
                evidence = prior.get("unlock_evidence") or {}
                proved_old_alert = (prior.get("helper_status") == "unlock_error_alert_pending"
                    and prior.get("password_action_attempted") is False
                    and prior.get("confirmation_pressed") is False
                    and isinstance(evidence, dict) and evidence.get("stage") == "preflight"
                    and prior.get("trade_account_fingerprint") == self.expected_fund_account_fingerprint
                    and prior.get("failure_category") == "trade_password_incorrect")
                if proved_old_alert:
                    self._save_credential_health({**prior, "state": "not_attempted",
                        "classification_repair": "helper_proved_pre_secret_stale_alert"})
                else:
                    raise FounderscNativeAXError("NATIVE_AX_UNLOCK_UNPROVEN_NO_RETRY:PRIOR_ATTEMPT")
            # Persist before the helper or Keychain boundary. A crash or transport
            # timeout cannot turn an uncertain password action into another try.
            credential_health.update(attempt_id=uuid.uuid4().hex, stage="helper_call")
            self._save_credential_health({**credential_health, "state": "attempt_claimed"})
            started = time.monotonic()
            try:
                unlocked = self.native.unlock_from_keychain(explicitly_enabled=True).as_dict()
            except FounderscNativePreSecretError:
                # This typed failure is raised only before the native helper is
                # invoked. The durable claim can safely become not_attempted.
                self._save_credential_health({**credential_health,
                    "state": "not_attempted", "helper_status": "not_invoked",
                    "password_action_attempted": False,
                    "confirmation_pressed": False,
                    "failure_category": "keychain_pre_action",
                    "remaining_attempts": None})
                raise
            except (OSError, ValueError, RuntimeError):
                self._save_credential_health({**self.credential_health, "state": "unproven_no_retry",
                                             "failure_category": "transport_unproven"})
                raise
            credential_health["helper_seconds"] = round(time.monotonic() - started, 4)
            credential_health["unlock_evidence"] = self._sanitized_unlock_evidence(unlocked)
            action = unlocked.get("action")
            action = action if isinstance(action, dict) else {}
            # A confirmed but slowly refreshed page may be recovered by reads
            # only. Neither this path nor a failed success readback repeats a
            # password, Return or confirmation.
            readback_candidate = str(unlocked.get("status") or "") == "unlocked" or (
                unlocked.get("status") == "unlock_unproven"
                and action.get("confirm_pressed") is True
                and unlocked.get("unlock_failure_category") in (None, "unclassified")
            )
            if not readback_candidate:
                category = str(
                    unlocked.get("unlock_failure_category") or "unclassified"
                ).strip().lower()
                if category not in {
                    "trade_password_incorrect",
                    "attempt_budget_exhausted",
                    "account_locked",
                    "unclassified",
                }:
                    category = "unclassified"
                remaining = unlocked.get("unlock_remaining_attempts")
                remaining_text = (
                    str(remaining)
                    if type(remaining) is int and 0 <= remaining <= 99
                    else "unknown"
                )
                cleared = (
                    "true"
                    if unlocked.get("secure_field_cleared_before_set") is True
                    else "false"
                )
                action = unlocked.get("action")
                action = action if isinstance(action, dict) else {}
                helper_status = str(unlocked.get("status") or "unknown")
                not_attempted = (helper_status in {"unlock_overlay_unproven", "unlock_surface_unproven",
                    "unlock_confirmation_unproven", "trade_password_input_invalid", "unlock_keyboard_or_focus_busy", "unlock_focus_unproven"}
                    and action.get("attempted") is False and action.get("confirm_pressed") is False
                    and category == "unclassified")
                not_attempted = not_attempted or (helper_status == "unlock_overlay_unproven"
                    and action.get("attempted") is False and action.get("confirm_pressed") is False
                    and category == "trade_password_incorrect"
                    and credential_health["unlock_evidence"].get("stage") == "overlay_check")
                not_attempted = not_attempted or (helper_status == "unlock_error_alert_pending"
                    and action.get("attempted") is False and action.get("confirm_pressed") is False
                    and category == "trade_password_incorrect"
                    and credential_health["unlock_evidence"].get("stage") == "preflight")
                self._save_credential_health({**credential_health, "state": "not_attempted" if not_attempted else "unproven_no_retry",
                    "helper_status": helper_status,
                    "password_action_attempted": action.get("attempted") if type(action.get("attempted")) is bool else None,
                    "failure_category": category,
                    "remaining_attempts": remaining if remaining_text != "unknown" else None,
                    "secure_field_cleared_before_set": cleared == "true",
                    "confirmation_pressed": action.get("confirm_pressed") is True,
                    "confirmation_mode": action.get("confirmation_mode") if action.get("confirmation_mode") in
                        {"none", "semantic", "guarded_ax_button", "secure_field_targeted_return"} else "unknown",
                    "login_notice_dismissed": unlocked.get("login_notice_dismissed") is True})
                raise FounderscNativeAXError(
                    ("NATIVE_AX_UNLOCK_NOT_ATTEMPTED:" if not_attempted else "NATIVE_AX_UNLOCK_UNPROVEN_NO_RETRY:") +
                    f"{category.upper()}:remaining={remaining_text}:"
                    f"field_cleared={cleared}"
                )
            credential_health.update(state="unproven_no_retry", stage="independent_readback",
                helper_status=str(unlocked.get("status") or "unknown"),
                password_action_attempted=action.get("attempted") if type(action.get("attempted")) is bool else None,
                confirmation_pressed=action.get("confirm_pressed") if type(action.get("confirm_pressed")) is bool else None,
                confirmation_mode=action.get("confirmation_mode") if action.get("confirmation_mode") in
                    {"none", "semantic", "guarded_ax_button", "secure_field_targeted_return"} else "unknown",
                remaining_attempts=None,
                secure_field_cleared_before_set=unlocked.get("secure_field_cleared_before_set") is True,
                login_notice_dismissed=unlocked.get("login_notice_dismissed") is True)
            self._save_credential_health(credential_health)
            read_started = time.monotonic()
            for index, delay in enumerate((0.0, 0.25, 0.75), start=1):
                if delay:
                    time.sleep(delay)
                try:
                    payload = self.native.probe(table_audit=True).as_dict()
                except (OSError, ValueError, RuntimeError):
                    credential_health.update(stage="readback_transport_unproven", readback_attempts=index)
                    self._save_credential_health(credential_health)
                    raise
                surface = str(payload.get("surface_state") or payload.get("status") or "")
                credential_health.update(readback_attempts=index, final_surface=surface if surface in
                    {"trade_ready", "query_only", "authentication_required", "incomplete", "screen_locked"} else "unknown",
                    readback_seconds=round(time.monotonic() - read_started, 4))
                if self._unlock_readiness_proven(payload):
                    credential_health.update(state="verified_by_single_unlock", stage="ready",
                        verified_at=datetime.now(timezone.utc).isoformat())
                    self._save_credential_health(credential_health)
                    break
                # A mismatched or ambiguous identity is not a refresh race.
                observed_account = str(payload.get("trade_account_fingerprint") or "")
                if (observed_account and observed_account != self.expected_fund_account_fingerprint
                        or payload.get("trade_account_fingerprint_count") not in (0, 1)
                        or payload.get("app_running") is not True
                        or payload.get("accessibility_trusted") is not True
                        or payload.get("screen_locked") is not False
                        or payload.get("unlock_failure_category") is not None):
                    break
            else:
                self._save_credential_health(credential_health)
            if credential_health["state"] != "verified_by_single_unlock":
                self._save_credential_health(credential_health)
                raise FounderscNativeAXError(
                    "NATIVE_AX_UNLOCK_UNPROVEN_NO_RETRY:READBACK:"
                    + credential_health.get("final_surface", "unknown")
                )
        if not self._account_bound(payload) or surface not in {"trade_ready", "query_only"}:
            raise FounderscNativeAXError(
                f"NATIVE_AX_ACCOUNT_SURFACE_NOT_READY:{surface or 'unknown'}"
            )
        if self._previous_credential_health().get("state") in {"attempt_claimed", "unproven_no_retry"}:
            # Only actual account-bound readiness clears the attempt fence.
            if not self._unlock_readiness_proven(payload):
                raise FounderscNativeAXError("NATIVE_AX_UNLOCK_UNPROVEN_NO_RETRY:READBACK_GATES")
            credential_health = {**self.credential_health, "state": "verified_by_account_bound_readback",
                "stage": "ready", "verified_at": datetime.now(timezone.utc).isoformat()}
            self._save_credential_health(credential_health)
        elif not self.credential_health:
            self._save_credential_health(credential_health)
        expected_side = "buy" if str(side).upper() == "BUY" else "sell"
        observed_side = str(payload.get("side") or "").strip().lower()
        if require_order_capability and (
            surface != "trade_ready" or observed_side != expected_side
        ):
            payload = self.native.open_order_surface(
                side=side,
                expected_fingerprint=self.expected_fund_account_fingerprint,
            ).as_dict()
            surface = str(payload.get("surface_state") or payload.get("status") or "")
            observed_side = str(payload.get("side") or "").strip().lower()
        capabilities = payload.get("capabilities")
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        helper_version = int(payload.get("helper_version") or 0)
        prepare = capabilities.get("prepare") is True
        submit = capabilities.get("submit") is True
        if require_order_capability and not (
            self._account_bound(payload)
            and surface == "trade_ready"
            and observed_side == expected_side
            and prepare
            and submit
            and helper_version >= NATIVE_HELPER_MIN_VERSION
            and NATIVE_ORDER_ADAPTER_PROMOTED
        ):
            raise FounderscNativeAXError(NATIVE_ORDER_ROUTE_NOT_PROMOTED)
        return {
            "status": "native_trade_ready" if surface == "trade_ready" else "native_query_ready",
            "environment": "live",
            "logical_account_id": "primary",
            "account_binding": "proven",
            "route": self.route,
            "template_name": "foundersc-native-ax",
            "template_version": str(helper_version),
            "surface_state": surface,
            "side": str(payload.get("side") or "unknown"),
            "prepare_capability": prepare,
            "submit_capability": submit,
            "reconcile_capability": True,
            "credential_health": credential_health,
            "submitted": False,
            "saved": False,
            "started": False,
        }

    @serialized_app_operation
    def ensure_login(self) -> dict[str, Any]:
        """Unlock the App trading area once; the web login is not used."""
        return self.ensure_native_ready(unlock_once=True)

    @serialized_app_operation
    def ensure_environment(
        self,
        *,
        target: str,
        expected_current: str = "any",
        logical_account_id: str = "primary",
        require_order_capability: bool = False,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        if str(target).lower() != "live":
            raise FounderscNativeAXError("NATIVE_APP_HAS_NO_MOCK_NAMESPACE")
        if str(expected_current).lower() not in {"any", "live"}:
            raise FounderscNativeAXError("NATIVE_APP_ENVIRONMENT_EXPECTATION_MISMATCH")
        if logical_account_id != "primary":
            raise FounderscNativeAXError("NATIVE_APP_LOGICAL_ACCOUNT_MISMATCH")
        ready = self.ensure_native_ready(unlock_once=True,
            require_order_capability=require_order_capability)
        return {
            **ready,
            "native_readiness": ready,
            "status": "environment_ready",
            "environment": "live",
            "environment_proof_complete": True,
            "environment_data_namespace": "live",
        }

    def _open_query_surface(self) -> dict[str, Any]:
        self.ensure_native_ready(unlock_once=True)
        payload = self.native.open_query_surface(
            expected_fingerprint=self.expected_fund_account_fingerprint,
        ).as_dict()
        if (
            str(payload.get("status") or "")
            not in {"query_surface_opened", "query_surface_ready"}
            or str(payload.get("surface_state") or "") != "query_only"
            or not self._account_bound(payload)
        ):
            raise FounderscNativeAXError("NATIVE_QUERY_SURFACE_OPEN_UNPROVEN")
        return payload

    def _open_cancel_surface(self) -> dict[str, Any]:
        self.ensure_native_ready(unlock_once=True)
        payload = self.native.open_cancel_surface(
            expected_fingerprint=self.expected_fund_account_fingerprint,
        ).as_dict()
        capabilities = payload.get("capabilities")
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        if (
            str(payload.get("status") or "") != "cancel_surface_ready"
            or str(payload.get("surface_state") or "") != "query_only"
            or not self._account_bound(payload)
            or int(payload.get("helper_version") or 0)
                < NATIVE_CANCEL_HELPER_MIN_VERSION
            or capabilities.get("cancel") is not True
        ):
            raise FounderscNativeAXError("NATIVE_CANCEL_SURFACE_OPEN_UNPROVEN")
        return payload

    def _query_submission_scope(self, kind: str, codes: set[str], *, sellable_only: bool = False) -> dict[str, Any]:
        """Validate submit-relevant cells, with an explicit complete-table proof.

        Every row's code/ID stays strict so an unreadable identity cannot hide
        a duplicate. Unrelated order status/fills and position valuation are
        accounting observations. SELL scope also excludes price and funds.
        """
        payload = self.native.read_query(
            kind=kind, expected_fingerprint=self.expected_fund_account_fingerprint,
        ).as_dict()
        raw = payload.get("query_readback") or {}
        if not self._account_bound(payload):
            raise FounderscNativeAXError("NATIVE_BUY_QUERY_ACCOUNT_UNPROVEN")
        if (payload.get("status") not in {"query_read", "query_parse_unproven"}
                or raw.get("capture_proven") is not True or raw.get("kind") != kind
                or raw.get("structural_parsing_proven") is not True
                or int(payload.get("helper_version") or 0) < 11):
            raise FounderscNativeAXError("NATIVE_BUY_QUERY_STRUCTURE_UNPROVEN")
        rows, cells = raw.get("rows"), raw.get("critical_cell_confidences")
        if (not isinstance(rows, list) or not isinstance(cells, list)
                or len(rows) != raw.get("row_count") or len(rows) != len(cells)
                or (not rows and raw.get("empty_state_proven") is not True)):
            raise FounderscNativeAXError("NATIVE_BUY_QUERY_ROWS_UNPROVEN")
        floor = float(raw.get("critical_confidence_floor") or 0)
        if not math.isfinite(floor) or not 0.5 <= floor <= 1:
            raise FounderscNativeAXError("NATIVE_BUY_QUERY_CONFIDENCE_UNPROVEN")
        selected, identities = [], set()
        for row, confidence in zip(rows, cells):
            def require(fields):
                if any(not math.isfinite(float(confidence.get(f, -1)))
                       or float(confidence.get(f, -1)) < floor for f in fields):
                    raise FounderscNativeAXError("NATIVE_BUY_QUERY_CELL_UNPROVEN")
            require(["证券代码"])
            code = _code(row.get("证券代码"))
            if kind == "positions":
                if code not in codes:
                    continue
                if code in identities:
                    raise FounderscNativeAXError("NATIVE_POSITION_NOT_UNIQUE")
                identities.add(code)
                require(["证券数量", "可卖数量"] + ([] if sellable_only else ["当前价"]))
                owned = _integer(row.get("证券数量"), field="POSITION_QUANTITY")
                sellable = _integer(row.get("可卖数量"), field="SELLABLE_QUANTITY")
                price = None if sellable_only else _decimal(row.get("当前价"), field="POSITION_PRICE")
                if owned < 0 or not 0 <= sellable <= owned or (price is not None and price <= 0):
                    raise FounderscNativeAXError("NATIVE_BUY_POSITION_INVALID")
                selected.append({"证券代码": code, "证券数量": str(owned),
                                 "可卖数量": str(sellable), "当前价": None if price is None else str(price)})
            else:
                require(["委托编号"])
                order_id = str(row.get("委托编号") or "").strip()
                if not order_id.isdigit() or order_id in identities:
                    raise FounderscNativeAXError("NATIVE_BUY_ORDER_ID_UNPROVEN")
                identities.add(order_id)
                item = {"证券代码": code, "委托编号": order_id}
                if code in codes:
                    require(["买卖标志", "委托价格", "委托数量"])
                    _side(row.get("买卖标志"))
                    if (_decimal(row.get("委托价格"), field="ORDER_PRICE") < 0
                            or _integer(row.get("委托数量"), field="ORDER_QUANTITY") <= 0):
                        raise FounderscNativeAXError("NATIVE_BUY_ORDER_TUPLE_UNPROVEN")
                    item.update({k: row[k] for k in ("买卖标志", "委托价格", "委托数量")})
                selected.append(item)
        observed = _parse_timestamp(raw.get("observed_at"))
        if sellable_only:
            try:
                if datetime.fromisoformat(str(raw.get("observed_at")).replace("Z", "+00:00")).tzinfo is None:
                    observed = None
            except ValueError:
                observed = None
        if observed is None:
            raise FounderscNativeAXError("NATIVE_BUY_QUERY_TIME_UNPROVEN")
        current = datetime.now(timezone.utc)
        if not -30 <= (current - observed).total_seconds() <= 60:
            raise FounderscNativeAXError("NATIVE_BUY_QUERY_STALE")
        result = {"kind": kind, "rows": selected, "row_count": len(selected),
                  "observed_at": observed.isoformat(), "capture_proven": True,
                  "scope": "sellable_only" if sellable_only else "new_buy_preflight", "scoped_codes": sorted(codes),
                  "observed_total_row_count": len(rows),
                  "critical_confidence_floor": floor,
                  "source_readback_sha256": hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                  "summary_values": dict(raw.get("summary_values") or {})}
        if kind == "positions" and not sellable_only:
            available = _decimal(result["summary_values"].get("可用"), field="AVAILABLE_CASH")
            if available < 0:
                raise FounderscNativeAXError("NATIVE_BUY_AVAILABLE_CASH_INVALID")
        self.last_query_readbacks[kind] = result
        return result

    @serialized_app_operation
    def read_buy_preflight_snapshot(self, *, trade_date: str, owned_codes: set[str]) -> dict[str, Any]:
        def read_once():
            self._open_query_surface()
            return self._query_submission_scope("positions", {c.split(".")[0] for c in owned_codes})
        positions, recovery = self._bounded_read_recovery(
            read_once, reset_query_surface=self._reset_query_surface_for_read_retry)
        if _parse_timestamp(positions["observed_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != trade_date:
            raise FounderscNativeAXError("NATIVE_BUY_QUERY_DATE_MISMATCH")
        return self._buy_snapshot(positions, trade_date=trade_date, recovery=recovery)

    def _buy_snapshot(self, positions: dict, *, trade_date: str, recovery: dict | None = None) -> dict:
        body = {"schema_version": "book-b-buy-preflight.v1", "trade_date": trade_date,
                "logical_account_id": "primary", "account_binding": "proven",
                "fund_account_binding_sha256": hashlib.sha256(self.expected_fund_account_fingerprint.encode()).hexdigest(),
                "observed_at": positions["observed_at"], "positions": positions,
                "read_recovery": recovery or {},
                "available_cash": float(_decimal(positions["summary_values"]["可用"], field="AVAILABLE_CASH"))}
        body["snapshot_sha256"] = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return body

    @classmethod
    def sellable_fallback_allowed(cls, exc: Exception) -> bool:
        """Only failed read evidence can select the independent SELL scope."""
        if not isinstance(exc, FounderscNativeAXError):
            return False
        code = cls._read_error_code(exc)
        return cls._retryable_read_error(exc) and (
            code.startswith("LIVE_ACCOUNT_SNAPSHOT_") or code.startswith("NATIVE_QUERY_"))

    @serialized_app_operation
    def read_sellable_snapshot(self, *, trade_date: str, owned_codes: set[str]) -> dict[str, Any]:
        from .book_b_capital import digest
        def read_once():
            self._open_query_surface()
            return self._query_submission_scope("positions", {c.split(".")[0] for c in owned_codes},
                                         sellable_only=True)
        positions, recovery = self._bounded_read_recovery(
            read_once, reset_query_surface=self._reset_query_surface_for_read_retry)
        if _parse_timestamp(positions["observed_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != trade_date:
            raise FounderscNativeAXError("NATIVE_SELL_QUERY_DATE_MISMATCH")
        body = {"schema_version": "book-b-sellable-only.v1", "trade_date": trade_date,
                "source": "foundersc_native_app", "environment": "live",
                "logical_account_id": "primary", "account_binding": "proven",
                "fund_account_binding_sha256": hashlib.sha256(self.expected_fund_account_fingerprint.encode()).hexdigest(),
                "observed_at": positions["observed_at"], "positions": positions,
                "read_recovery": recovery, "available_cash": None, "nav": None}
        body["snapshot_sha256"] = digest(body)
        return body

    def _query(self, kind: str, *, history_trade_date: str | None = None) -> dict[str, Any]:
        self.last_normalized_history_readbacks.pop(kind, None)
        last_error = f"NATIVE_QUERY_{kind.upper()}_UNPROVEN"
        for attempt in range(2):
            payload = self.native.read_query(
                kind=kind,
                expected_fingerprint=self.expected_fund_account_fingerprint,
                **({"refresh_history": True, "history_trade_date": history_trade_date}
                   if history_trade_date is not None else
                   {"refresh_history": True} if kind in {"history-orders", "history-trades"} else {}),
            ).as_dict()
            readback = payload.get("query_readback")
            readback = dict(readback) if isinstance(readback, dict) else {}
            if self._account_bound(payload):
                self.last_query_readbacks[kind] = readback
            basic_proven = bool(
                str(payload.get("status") or "")
                    in {"query_read", "query_parse_unproven"}
                and self._account_bound(payload)
                and readback.get("capture_proven") is True
                and str(readback.get("kind") or "") == kind
                and isinstance(readback.get("rows"), list)
                and all(isinstance(row, dict) for row in readback["rows"])
                and type(readback.get("row_count")) is int
            )
            if basic_proven:
                rows = [
                    dict(row)
                    for row in readback["rows"]
                    if isinstance(row, dict)
                ]
                if len(rows) != readback["row_count"]:
                    last_error = (
                        f"NATIVE_QUERY_{kind.upper()}_ROW_COUNT_MISMATCH"
                    )
                else:
                    parsing_proven = readback.get("parsing_proven") is True
                    bounded_order_readback = bool(
                        attempt == 1
                        and self._bounded_order_readback(kind, readback, rows)
                    )
                    zero_normalizations = []
                    if bounded_order_readback:
                        for row in rows:
                            if str(row.get("成交数量") or "").strip() in {"O", "o", "◎"}:
                                zero_normalizations.append({"order_id": row["委托编号"], "raw": row["成交数量"]})
                                row["成交数量"] = "0"
                    try:
                        if kind == "history-trades" and parsing_proven:
                            self._normalize_historical_sell_quantities(rows)
                        self._validate_rows(kind, rows)
                    except FounderscNativeAXError as exc:
                        last_error = str(exc)
                    else:
                        if not parsing_proven and not bounded_order_readback:
                            last_error = f"NATIVE_QUERY_{kind.upper()}_UNPROVEN"
                            continue
                        result = {
                            **readback,
                            "rows": rows,
                            "targeted_reread_used": attempt == 1,
                            "bounded_zero_fill_normalizations": zero_normalizations,
                            "bounded_order_readback_used": bounded_order_readback,
                            "bounded_low_confidence_headers": (
                                list(
                                    readback.get(
                                        "low_confidence_critical_headers"
                                    ) or []
                                )
                                if bounded_order_readback
                                else []
                            ),
                        }
                        if kind in {"history-orders", "history-trades"}:
                            self.last_normalized_history_readbacks[kind] = result
                        return result
            elif self._account_bound(payload):
                last_error = f"NATIVE_QUERY_{kind.upper()}_UNPROVEN"
            else:
                raise FounderscNativeAXError(
                    f"NATIVE_QUERY_{kind.upper()}_ACCOUNT_UNPROVEN"
                )
            if attempt == 0:
                continue
        raise FounderscNativeAXError(last_error)

    @staticmethod
    def _bounded_order_readback(
        kind: str,
        readback: dict[str, Any],
        rows: list[dict[str, Any]],
    ) -> bool:
        """Allow one narrow OCR fallback; trade rows must corroborate it later."""
        if kind != "today-orders":
            return False
        low_headers = set(readback.get("low_confidence_critical_headers") or [])
        if not low_headers or not low_headers.issubset({"成交数量", "状态说明"}):
            return False
        if readback.get("critical_confidence_proven") is not False:
            return False
        required_headers = {
            "证券代码",
            "委托时间",
            "买卖标志",
            "状态说明",
            "委托价格",
            "委托数量",
            "委托编号",
            "成交数量",
        }
        if not required_headers.issubset(set(readback.get("headers") or [])):
            return False
        cell_confidences = readback.get("critical_cell_confidences")
        for index, row in enumerate(rows):
            filled = str(row.get("成交数量") or "").strip()
            # A strict-confidence row may coexist with another row's bounded
            # zero. Never extend the zero fallback to a nonzero uncertain cell.
            if isinstance(cell_confidences, list) and len(cell_confidences) == len(rows):
                cells = cell_confidences[index]
                if isinstance(cells, dict) and all(
                    type(cells.get(header)) in {int, float}
                    and 0.5 <= cells[header] <= 1.0
                    for header in required_headers
                ):
                    continue
            if re.fullmatch(r"(?:0+(?:\.0+)?)?", filled) is None:
                # Observed OCR round glyphs in the zero-fill cell. Only this
                # bounded second-read path may interpret it, with a zero
                # execution price and independent per-order trade proof.
                if filled not in {"O", "o", "◎"} or str(row.get("成交价格") or "").strip() not in {"0", "0.0", "0.00", "0.000", "0.0000"}:
                    return False
            if _status(row.get("状态说明")) not in {
                BrokerStatus.ACCEPTED,
                BrokerStatus.CANCELLED,
                BrokerStatus.REJECTED,
            }:
                return False
        return True

    @staticmethod
    def _validate_order_trade_cross_readback(
        orders: dict[str, Any],
        trades: dict[str, Any],
    ) -> None:
        if orders.get("bounded_order_readback_used") is not True:
            return
        traded_by_order: dict[str, int] = {}
        for row in trades["rows"]:
            if _is_cancel_trade_row(row):
                continue
            order_id = str(row.get("委托编号") or "").strip()
            traded_by_order[order_id] = traded_by_order.get(order_id, 0) + _integer(
                row.get("成交数量"), field="TRADE_QUANTITY"
            )
        for row in orders["rows"]:
            order_id = str(row.get("委托编号") or "").strip()
            reported = _integer(
                row.get("成交数量"),
                field="ORDER_FILLED_QUANTITY",
                blank_zero=True,
            )
            if reported != traded_by_order.get(order_id, 0):
                raise FounderscNativeAXError(
                    "NATIVE_ORDER_TRADE_ZERO_FILL_CROSSCHECK_FAILED"
                )

    @staticmethod
    def _order_readback_locator(orders: dict[str, Any]) -> dict[str, Any]:
        return {
            "order_readback_mode": (
                "bounded_known_status_zero_fill"
                if orders.get("bounded_order_readback_used") is True
                else "strict_confidence"
            ),
            "bounded_low_confidence_headers": list(
                orders.get("bounded_low_confidence_headers") or []
            ),
            "targeted_order_reread_used": bool(
                orders.get("targeted_reread_used")
            ),
            "observed_order_row_count": len(orders.get("rows") or []),
            "bounded_zero_fill_normalizations": list(orders.get("bounded_zero_fill_normalizations") or []),
        }

    @staticmethod
    def _native_submit_evidence(payload: dict[str, Any]) -> dict[str, Any]:
        action = payload.get("action")
        action = dict(action) if isinstance(action, dict) else {}
        result = payload.get("result_readback")
        result = dict(result) if isinstance(result, dict) else {}
        return {
            "native_helper_status": str(payload.get("status") or ""),
            "native_order_readback": {key: value for key, value in dict(payload.get("order_readback") or {}).items()
                if key in {"code", "side", "price", "quantity", "field_mapping_proven"}},
            "native_action": {
                key: action.get(key)
                for key in (
                    "attempted",
                    "succeeded",
                    "requires_user_input",
                    "confirm_pressed",
                    "confirmation_mode",
                )
                if key in action
            },
            "native_result_readback": {
                key: result.get(key)
                for key in (
                    "kind",
                    "status",
                    "broker_order_id",
                    "message_matched",
                    "acknowledgment_pressed",
                    "acknowledgment_mode",
                    "observed_at",
                )
                if key in result
            },
        }

    @staticmethod
    def _native_result_order_id(evidence: dict[str, Any]) -> str | None:
        result = evidence.get("native_result_readback")
        result = dict(result) if isinstance(result, dict) else {}
        value = str(result.get("broker_order_id") or "").strip()
        if (
            result.get("message_matched") is True
            and re.fullmatch(r"\d{1,32}", value)
        ):
            return value
        return None

    @classmethod
    def _baseline_order_readback_locator(
        cls,
        orders: dict[str, Any],
    ) -> dict[str, Any]:
        current = cls._order_readback_locator(orders)
        return {f"baseline_{key}": value for key, value in current.items()}

    @staticmethod
    def _durable_baseline_locator(locator: dict[str, Any]) -> dict[str, Any]:
        keys = {
            "baseline_order_ids",
            "baseline_order_count",
            "baseline_observed_at",
            "baseline_order_readback_mode",
            "baseline_bounded_low_confidence_headers",
            "baseline_bounded_zero_fill_normalizations",
            "baseline_targeted_order_reread_used",
            "comparison",
            "native_helper_status",
            "native_action",
            "native_result_readback",
        }
        return {key: locator[key] for key in keys if key in locator}

    @staticmethod
    def _normalize_historical_sell_quantities(rows: list[dict[str, Any]]) -> None:
        """Preserve Founder's signed history cells while exposing share counts."""
        for row in rows:
            quantity = _integer(row.get("成交数量"), field="TRADE_QUANTITY")
            if quantity >= 0:
                continue
            price = _decimal(row.get("成交价格"), field="TRADE_PRICE")
            amount = _decimal(row.get("成交金额"), field="TRADE_AMOUNT")
            if (_side(row.get("买卖标志")) != "SELL"
                    or _is_cancel_trade_row(row)
                    or price <= 0
                    or amount != price * -quantity):
                raise FounderscNativeAXError("NATIVE_QUERY_SIGNED_TRADE_QUANTITY_UNPROVEN")
            row["native_raw_trade_quantity"] = row["成交数量"]
            row["成交数量"] = str(-quantity)

    @staticmethod
    def _validate_rows(kind: str, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            if kind == "positions":
                _code(row.get("证券代码"))
                for field in ("证券数量", "可卖数量"):
                    if _integer(row.get(field), field=field) < 0:
                        raise FounderscNativeAXError(f"NATIVE_QUERY_{field}_NEGATIVE")
                for field in ("当前价", "最新市值"):
                    if _decimal(row.get(field), field=field) < 0:
                        raise FounderscNativeAXError(f"NATIVE_QUERY_{field}_NEGATIVE")
            elif kind in {"today-orders", "history-orders"}:
                _code(row.get("证券代码"))
                _side(row.get("买卖标志"))
                if kind == "history-orders" and re.fullmatch(
                    r"\d{8}", str(row.get("委托日期") or "").strip()
                ) is None:
                    raise FounderscNativeAXError(
                        "NATIVE_QUERY_ORDER_DATE_MALFORMED"
                    )
                if _decimal(row.get("委托价格"), field="ORDER_PRICE") < 0:
                    raise FounderscNativeAXError("NATIVE_QUERY_ORDER_PRICE_NEGATIVE")
                requested = _integer(row.get("委托数量"), field="ORDER_QUANTITY")
                filled = _integer(
                    row.get("成交数量"), field="ORDER_FILLED_QUANTITY", blank_zero=True
                )
                if requested <= 0 or filled < 0 or filled > requested:
                    raise FounderscNativeAXError("NATIVE_QUERY_ORDER_QUANTITY_INVALID")
                if re.fullmatch(r"\d+", str(row.get("委托编号") or "").strip()) is None:
                    raise FounderscNativeAXError("NATIVE_QUERY_ORDER_ID_MALFORMED")
                _status(row.get("状态说明"))
            elif kind in {"today-trades", "history-trades"}:
                _code(row.get("证券代码"))
                _side(row.get("买卖标志"))
                if kind == "history-trades" and re.fullmatch(
                    r"\d{8}", str(row.get("成交日期") or "").strip()
                ) is None:
                    raise FounderscNativeAXError(
                        "NATIVE_QUERY_TRADE_DATE_MALFORMED"
                    )
                if _integer(row.get("成交数量"), field="TRADE_QUANTITY") <= 0:
                    raise FounderscNativeAXError("NATIVE_QUERY_TRADE_QUANTITY_INVALID")
                if _is_cancel_trade_row(row):
                    if _decimal(row.get("成交价格"), field="TRADE_PRICE") != 0:
                        raise FounderscNativeAXError(
                            "NATIVE_QUERY_CANCEL_EVENT_PRICE_INVALID"
                        )
                    if str(row.get("成交编号") or "").strip() and re.fullmatch(
                        r"\d+", str(row.get("成交编号") or "").strip()
                    ) is None:
                        raise FounderscNativeAXError(
                            "NATIVE_QUERY_成交编号_MALFORMED"
                        )
                    fields = ("委托编号",)
                else:
                    if _decimal(row.get("成交价格"), field="TRADE_PRICE") <= 0:
                        raise FounderscNativeAXError(
                            "NATIVE_QUERY_TRADE_PRICE_INVALID"
                        )
                    fields = ("成交编号", "委托编号")
                for field in fields:
                    if re.fullmatch(r"\d+", str(row.get(field) or "").strip()) is None:
                        raise FounderscNativeAXError(f"NATIVE_QUERY_{field}_MALFORMED")
            elif kind == "funds":
                for field in ("资金余额", "可用资金", "总资产"):
                    _decimal(row.get(field), field=field)

    @staticmethod
    def _position_for(plan: TradePlan, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        bare = plan.code.split(".", 1)[0]
        matches = [row for row in rows if str(row.get("证券代码") or "") == bare]
        if len(matches) > 1:
            raise FounderscNativeAXError("NATIVE_POSITION_NOT_UNIQUE")
        return matches[0] if matches else None

    @staticmethod
    def _matching_orders(
        plan: TradePlan,
        rows: list[dict[str, Any]],
        requested_shares: int,
    ) -> list[dict[str, Any]]:
        bare = plan.code.split(".", 1)[0]
        expected_price = Decimal(str(plan.limit_price))
        return [
            row
            for row in rows
            if str(row.get("证券代码") or "") == bare
            and _side(row.get("买卖标志")) == plan.side.upper()
            and _decimal(row.get("委托价格"), field="ORDER_PRICE") == expected_price
            and _integer(row.get("委托数量"), field="ORDER_QUANTITY")
            == requested_shares
        ]

    def _read_probe_facts_once(self) -> dict[str, Any]:
        """Read and validate one complete pre-submit snapshot, without writes."""
        self.last_query_readbacks = {}
        self._open_query_surface()
        positions = self._query("positions")
        orders = self._query("today-orders")
        trades = self._query("today-trades")
        self._validate_order_trade_cross_readback(orders, trades)
        summary = positions.get("summary_values")
        summary = dict(summary) if isinstance(summary, dict) else {}
        required_summary = {"资产", "股票市值", "余额", "可用", "可取"}
        if not required_summary.issubset(summary):
            raise FounderscNativeAXError("NATIVE_POSITION_FUNDS_UNPROVEN")
        total_assets = _decimal(summary["资产"], field="TOTAL_ASSETS")
        securities = _decimal(
            summary["股票市值"], field="SECURITIES_VALUE"
        )
        available = _decimal(summary["可用"], field="AVAILABLE_CASH")
        balance = _decimal(summary["余额"], field="CASH_BALANCE")
        withdrawable = _decimal(summary["可取"], field="WITHDRAWABLE_CASH")
        if (
            total_assets <= 0
            or securities < 0
            or balance < 0
            or available < 0
            or withdrawable < 0
        ):
            raise FounderscNativeAXError("NATIVE_POSITION_FUNDS_UNPROVEN")
        cash_field = _asset_equation_cash_field(
            total_assets=total_assets, securities=securities, balance=balance,
            available=available, withdrawable=withdrawable,
            reason_prefix="NATIVE_POSITION_FUNDS",
        )
        if cash_field == "available_cash" and (
            (available > balance and not _same_day_sell_fill_proven(trades["rows"]))
            or (available < balance and not _same_day_buy_fill_proven(trades["rows"])
                and not pending_buy_reservation_evidence(
                    orders["rows"], balance=balance, available=available))
        ):
            raise FounderscNativeAXError("NATIVE_POSITION_FUNDS_FILL_DIRECTION_UNPROVEN")
        return positions

    @staticmethod
    def _manual_position_shares(plan: TradePlan, position_shares: int) -> int:
        """Keep only the active split's proved parent fill out of manual shares."""
        from .entry_clock_pilot import TAG, active_child, authorized_child

        if (plan.side.upper() == "BUY" and plan.plan_id.endswith(TAG)
                and authorized_child(plan)):
            parent_filled = active_child.get()["filled"]
            if (type(parent_filled) is not int or parent_filled < 0
                    or position_shares < parent_filled):
                raise FounderscNativeAXError("NATIVE_PILOT_PARENT_POSITION_UNPROVEN")
            return position_shares - parent_filled
        return position_shares

    @serialized_app_operation
    def probe(self, plan: TradePlan, *, buy_codes: set[str] | None = None) -> BrokerCapability:
        self.last_query_readbacks = {}
        try:
            batch = self._batch_for(plan)
            if batch is not None:
                self.ensure_native_ready(unlock_once=False)
                position = self._position_for(plan, batch["positions"]["rows"])
                owned = _integer(position["证券数量"], field="POSITION_QUANTITY") if position else 0
                sellable = _integer(position["可卖数量"], field="SELLABLE_QUANTITY") if position else 0
                return replace(batch["capability"],
                               manual_position_shares=self._manual_position_shares(plan, owned),
                               owned_position_shares=owned, sellable_shares=sellable,
                               locator_proof={"batch_preflight_reused": True})
            ready = self.ensure_native_ready(unlock_once=True)
            scoped_sell = self.scoped_sell_preflight and plan.side.upper() == "SELL"
            def read_probe():
                if scoped_sell:
                    snapshot = self.read_sellable_snapshot(trade_date=plan.trade_date, owned_codes={plan.code})
                    self._query_submission_scope("today-orders", {plan.code.split(".")[0]}, sellable_only=True)
                    return snapshot["positions"]
                if self.scoped_buy_preflight and plan.side.upper() == "BUY":
                    self._open_query_surface()
                    positions = self._query_submission_scope("positions", buy_codes or {plan.code.split(".")[0]})
                    self._query_submission_scope("today-orders", buy_codes or {plan.code.split(".")[0]})
                    return positions
                return self._read_probe_facts_once()
            positions, recovery = self._bounded_read_recovery(
                read_probe,
                reset_query_surface=self._reset_query_surface_for_read_retry,
            )
            cancel_ready = (self._open_cancel_surface() if not scoped_sell and
                            (not self.scoped_buy_preflight or plan.side.upper() != "BUY") else {})
            order_ready = self.ensure_native_ready(
                require_order_capability=True,
                unlock_once=True,
                side=plan.side,
            )
            position = self._position_for(plan, positions["rows"])
            owned = (
                _integer(position.get("证券数量"), field="POSITION_QUANTITY")
                if position else 0
            )
            sellable = (
                _integer(position.get("可卖数量"), field="SELLABLE_QUANTITY")
                if position else 0
            )
            submit = bool(
                order_ready["prepare_capability"]
                and order_ready["submit_capability"]
                and int(order_ready["template_version"]) >= NATIVE_HELPER_MIN_VERSION
                and NATIVE_ORDER_ADAPTER_PROMOTED
            )
            return BrokerCapability(
                ready=True,
                environment="live",
                logical_account_id=plan.logical_account_id,
                supports_submit=submit,
                supports_reconcile=True,
                supports_cancel=bool(
                    int(cancel_ready.get("helper_version") or 0)
                    >= NATIVE_CANCEL_HELPER_MIN_VERSION
                ),
                route=self.route,
                account_binding="proven",
                capabilities={
                    "native_prepare": True,
                    "native_submit": True,
                    "native_positions": True,
                    "native_orders": True,
                    "native_trades": not scoped_sell,
                    "native_position_funds_summary": not scoped_sell,
                    "sellable_only": scoped_sell,
                    "native_funds_query": False,
                    "native_cancel": bool(cancel_ready),
                    "opencli_used": False,
                },
                reason="" if submit else NATIVE_ORDER_ROUTE_NOT_PROMOTED,
                locator_proof={"read_recovery": recovery},
                manual_position_shares=self._manual_position_shares(plan, owned),
                owned_position_shares=owned,
                sellable_shares=sellable,
                t1_blocked=bool(plan.side.upper() == "SELL" and
                                (plan.shares > sellable if scoped_sell else owned > sellable)),
                position_source="foundersc_native_app",
                template_name="foundersc-native-ax",
                template_version=ready["template_version"],
            )
        except Exception as exc:
            return BrokerCapability(
                ready=False,
                environment=plan.environment,
                logical_account_id=plan.logical_account_id,
                supports_submit=False,
                supports_reconcile=False,
                supports_cancel=False,
                route=self.route,
                account_binding="unproven",
                reason=f"NATIVE_APP_PROBE_FAILED:{self._read_error_code(exc) if isinstance(exc, FounderscNativeAXError) else type(exc).__name__}",
                locator_proof=self._failed_read_evidence(exc),
                template_name="foundersc-native-ax",
            )

    @serialized_app_operation
    def probe_cancel(
        self,
        plan: TradePlan,
        previous: dict[str, Any],
    ) -> BrokerCapability:
        """Prove one exact cancel target without changing row selection.

        The submit probe deliberately ends on the BUY/SELL form. It is the
        wrong precondition for cancellation and used to create the sequence
        ``cancel -> query/order form -> stop``. This dedicated probe uses the
        helper's non-mutating exact-row/control proof, leaves the App
        on the cancel surface, and caches it for the one post-claim cancel.
        """
        order_id = str(
            previous.get("broker_order_id") or previous.get("order_id") or ""
        ).strip()
        shares = int(previous.get("requested_shares") or plan.shares)
        if not order_id:
            raise FounderscNativeAXError("NATIVE_CANCEL_ORDER_ID_MISSING_NO_RETRY")
        # A cancel probe is allowed the same single unattended unlock recovery
        # as the ordinary native route. This is read-only with respect to the
        # broker order: the helper does not change checkbox selection.
        self.ensure_native_ready(unlock_once=True)
        payload = self.native.probe_cancel_selection(
            order_id=order_id,
            code=plan.code,
            side=plan.side,
            price=plan.limit_price,
            quantity=shares,
            expected_fingerprint=self.expected_fund_account_fingerprint,
            explicitly_enabled=True,
        ).as_dict()
        readback = payload.get("cancel_readback")
        readback = dict(readback) if isinstance(readback, dict) else {}
        try:
            status = _status(readback.get("order_status"))
            exact = bool(
                str(payload.get("status") or "") == "cancel_target_ready"
                and self._account_bound(payload)
                and int(payload.get("helper_version") or 0)
                    >= NATIVE_CANCEL_HELPER_MIN_VERSION
                and readback.get("selection_proven") is False
                and str(readback.get("selection_proof_mode") or "") in {
                    "exact_order_tuple",
                    "exact_numeric_tuple_bounded_side_suffix",
                }
                and readback.get("target_match_count") == 1
                and readback.get("cancel_control_count") == 1
                and readback.get("cancel_clicked") is False
                and str(readback.get("order_id") or "") == order_id
                and str(readback.get("code") or "")
                    == plan.code.split(".", 1)[0]
                and _side(readback.get("side")) == plan.side.upper()
                and _integer(readback.get("quantity"), field="CANCEL_QUANTITY")
                    == shares
                and _decimal(readback.get("price"), field="CANCEL_PRICE")
                    == Decimal(str(plan.limit_price))
            )
        except FounderscNativeAXError:
            exact = False
            status = BrokerStatus.UNKNOWN
        if not exact or status not in {
            BrokerStatus.ACCEPTED,
            BrokerStatus.PARTIAL,
        }:
            raise FounderscNativeAXError(
                "NATIVE_CANCEL_PREFLIGHT_STATUS_UNPROVEN"
            )
        filled = int(previous.get("filled_shares") or 0)
        current = BrokerReceipt(
            status=status,
            order_id=order_id,
            strategy_id=str(
                previous.get("broker_strategy_id")
                or previous.get("strategy_id")
                or ""
            ).strip() or None,
            receipt_mapping=True,
            requested_shares=shares,
            filled_shares=filled,
            remaining_shares=max(0, shares - filled),
            order_price=plan.limit_price,
            active=True,
            account_binding="proven",
            locator_proof={
                "cancel_preflight_target_match_count": 1,
                "cancel_preflight_selection_proof_mode": str(
                    readback.get("selection_proof_mode") or ""
                ),
                "cancel_preflight_selected_then_cleared": True,
            },
            template_name="foundersc-native-ax",
            template_version=str(payload.get("helper_version") or ""),
            reason="native_exact_cancel_row_selected_then_cleared",
            conclusive=True,
            retry_allowed=False,
            echoed=self._echo(plan, shares),
            field_readback={
                **readback,
                "cancel_clicked": False,
            },
        )
        self._prepared_cancels[plan.plan_id] = {
            "plan_hash": plan.plan_hash,
            "order_id": order_id,
            "requested_shares": shares,
            "current": current,
            "cancel_surface_ready": True,
        }
        helper_version = int(payload.get("helper_version") or 0)
        return BrokerCapability(
            ready=True,
            environment="live",
            logical_account_id=plan.logical_account_id,
            supports_submit=False,
            supports_reconcile=True,
            supports_cancel=True,
            route=self.route,
            account_binding="proven",
            capabilities={
                "native_cancel": True,
                "native_cancel_exact_order_preflight": True,
                "native_cancel_surface_ready": True,
                "opencli_used": False,
            },
            reason="",
            template_name="foundersc-native-ax",
            template_version=str(helper_version),
        )

    @staticmethod
    def _echo(plan: TradePlan, requested_shares: int) -> dict[str, Any]:
        return {
            "code": plan.code,
            "side": plan.side,
            "shares": int(requested_shares),
            "limit_price": float(plan.limit_price),
        }

    @staticmethod
    def _safe_rejection(
        plan: TradePlan,
        reason: str,
        *,
        requested_shares: int,
        field_readback: dict[str, Any] | None = None,
        locator_proof: dict[str, Any] | None = None,
    ) -> BrokerReceipt:
        return BrokerReceipt(
            status=BrokerStatus.REJECTED,
            requested_shares=requested_shares,
            remaining_shares=requested_shares,
            account_binding="proven",
            locator_proof=dict(locator_proof or {}),
            template_name="foundersc-native-ax",
            reason=reason,
            error_code=reason,
            conclusive=True,
            retry_allowed=False,
            echoed=FounderscNativeAXBrokerAdapter._echo(plan, requested_shares),
            field_readback={
                "submitted": False,
                "saved": False,
                "started": False,
                **dict(field_readback or {}),
            },
        )

    @staticmethod
    def _native_order_readback(
        plan: TradePlan,
        payload: dict[str, Any],
        requested_shares: int,
    ) -> tuple[dict[str, Any], bool]:
        readback = payload.get("order_readback")
        readback = dict(readback) if isinstance(readback, dict) else {}
        try:
            matched = bool(
                readback.get("field_mapping_proven") is True
                and readback.get("submit_control_count") == 1
                and str(readback.get("code") or "") == plan.code.split(".", 1)[0]
                and _side(readback.get("side")) == plan.side.upper()
                and _integer(readback.get("quantity"), field="PREPARED_QUANTITY")
                == requested_shares
                and _decimal(readback.get("price"), field="PREPARED_PRICE")
                == Decimal(str(plan.limit_price))
            )
        except FounderscNativeAXError:
            matched = False
        return readback, matched

    def _order_snapshot(self) -> dict[str, Any]:
        self._open_query_surface()
        return self._query("today-orders")

    @serialized_app_operation
    def prepare(
        self,
        plan: TradePlan,
        *,
        requested_shares: int | None = None,
    ) -> BrokerReceipt:
        shares = int(requested_shares or plan.shares)
        baseline_locator: dict[str, Any] = {}
        try:
            batch = self._batch_for(plan)
            if batch is not None and (plan.plan_id in batch["used"] or shares != plan.shares):
                raise FounderscNativeAXError("NATIVE_BATCH_PLAN_ALREADY_USED_OR_CHANGED")
            if batch is not None:
                orders = batch["orders"]
            elif self.scoped_sell_preflight and plan.side == "SELL":
                self._open_query_surface()
                orders = self._query_submission_scope("today-orders", {plan.code.split(".")[0]}, sellable_only=True)
            else:
                orders = self._order_snapshot()
            if batch is None and orders.get("bounded_order_readback_used") is True:
                self._open_query_surface()
                self._validate_order_trade_cross_readback(
                    orders,
                    self._query("today-trades"),
                )
            baseline_ids = sorted(batch["order_ids"] if batch is not None else (
                str(row["委托编号"]).strip() for row in orders["rows"]
            ))
            baseline_locator = {
                **self._baseline_order_readback_locator(orders),
                "baseline_order_ids": baseline_ids,
                "baseline_order_count": len(baseline_ids),
                "baseline_observed_at": orders.get("observed_at"),
                "comparison": "code+side+price+quantity+new_order_id",
            }
            matches = self._matching_orders(plan, orders["rows"], shares)
            if matches and plan.side == "BUY" and plan.plan_id.endswith(":pilot0946"):
                from .entry_clock_pilot import active_child, authorized_child
                parent = active_child.get()
                if authorized_child(plan) and len(matches) == 1:
                    row = matches[0]
                    if (str(row.get("委托编号") or "").strip() == parent["order_id"]
                            and str(row.get("委托日期") or str(orders.get("observed_at") or "")[:10]).replace("-", "") == plan.trade_date.replace("-", "")
                            and _status(row.get("状态说明")).value == parent["status"]
                            and parent["status"] in {"filled","cancelled"}
                            and _integer(row.get("成交数量"),field="PARENT_FILLED")==parent["filled"]):
                        baseline_locator["split_parent_order_id"] = parent["order_id"]
                        matches = []
            if matches:
                return self._safe_rejection(
                    plan,
                    "NATIVE_PREEXISTING_EXACT_ORDER_BLOCKS_SUBMIT",
                    requested_shares=shares,
                    field_readback={"baseline_exact_order_match_count": len(matches)},
                    locator_proof={
                        **baseline_locator,
                        "baseline_exact_order_match_count": len(matches),
                    },
                )
            self.ensure_native_ready(
                require_order_capability=True,
                unlock_once=True,
                side=plan.side,
            )
            payload = self.native.prepare_order(
                code=plan.code,
                side=plan.side,
                price=plan.limit_price,
                quantity=shares,
                expected_fingerprint=self.expected_fund_account_fingerprint,
            ).as_dict()
        except Exception as exc:
            return self._safe_rejection(
                plan,
                f"NATIVE_PREPARE_FAILED:{type(exc).__name__}",
                requested_shares=shares,
                locator_proof=baseline_locator,
            )
        readback, matched = self._native_order_readback(plan, payload, shares)
        if str(payload.get("status") or "") != "prepared" or not matched:
            return self._safe_rejection(
                plan,
                "NATIVE_PREPARE_FIELD_READBACK_MISMATCH",
                requested_shares=shares,
                field_readback=readback,
                locator_proof=baseline_locator,
            )
        self._prepared[plan.plan_id] = {
            "plan_hash": plan.plan_hash,
            "shares": shares,
            "baseline_order_ids": baseline_ids,
            "baseline_observed_at": orders.get("observed_at"),
            "baseline_locator_proof": dict(baseline_locator),
        }
        return BrokerReceipt(
            status=BrokerStatus.PREPARED,
            requested_shares=shares,
            remaining_shares=shares,
            order_price=plan.limit_price,
            account_binding="proven",
            locator_proof=baseline_locator,
            template_name="foundersc-native-ax",
            template_version=str(payload.get("helper_version") or "") or None,
            reason="native_form_exact_readback_prepared",
            conclusive=True,
            retry_allowed=False,
            echoed=self._echo(plan, shares),
            field_readback={
                **readback,
                "baseline_order_count": len(baseline_ids),
                "submitted": False,
                "saved": False,
                "started": False,
            },
        )

    @serialized_app_operation
    def prepare_readonly(
        self,
        plan: TradePlan,
        *,
        expected_fund_account_fingerprint: str,
        requested_shares: int | None = None,
    ) -> BrokerReceipt:
        if str(expected_fund_account_fingerprint or "").strip() != (
            self.expected_fund_account_fingerprint
        ):
            raise FounderscNativeAXError("NATIVE_AX_ACCOUNT_BINDING_MISMATCH")
        shares = int(requested_shares or plan.shares)
        try:
            self.ensure_native_ready(
                require_order_capability=True,
                unlock_once=True,
                side=plan.side,
            )
            payload = self.native.prepare_order(
                code=plan.code,
                side=plan.side,
                price=plan.limit_price,
                quantity=shares,
                expected_fingerprint=self.expected_fund_account_fingerprint,
                clear_after_readback=True,
            ).as_dict()
        except Exception as exc:
            return self._safe_rejection(
                plan,
                f"NATIVE_READONLY_PREPARE_FAILED:{type(exc).__name__}",
                requested_shares=shares,
            )
        readback, matched = self._native_order_readback(plan, payload, shares)
        readback = {
            **readback,
            "native_helper_status": str(payload.get("status") or ""),
            "native_helper_reason": str(payload.get("reason") or ""),
            "native_action": {
                key: value
                for key, value in dict(payload.get("action") or {}).items()
                if key
                in {
                    "attempted",
                    "succeeded",
                    "requires_user_input",
                    "confirm_pressed",
                    "confirmation_mode",
                }
            },
        }
        if (
            str(payload.get("status") or "") != "prepared"
            or not matched
            or readback.get("form_cleared") is not True
        ):
            return self._safe_rejection(
                plan,
                "NATIVE_READONLY_PREPARE_UNPROVEN",
                requested_shares=shares,
                field_readback=readback,
            )
        return BrokerReceipt(
            status=BrokerStatus.PREPARED,
            requested_shares=shares,
            remaining_shares=shares,
            order_price=plan.limit_price,
            account_binding="proven",
            template_name="foundersc-native-ax",
            template_version=str(payload.get("helper_version") or "") or None,
            reason="native_form_exact_readback_cleared_without_submit",
            conclusive=True,
            retry_allowed=False,
            echoed=self._echo(plan, shares),
            field_readback={
                **readback,
                "submitted": False,
                "saved": False,
                "started": False,
            },
        )

    def _reconcile_rows(
        self,
        plan: TradePlan,
        *,
        requested_shares: int,
        baseline_order_ids: set[str] | None = None,
        expected_order_id: str | None = None,
        expected_order_time: str | None = None,
        allow_terminal_identity_mismatch: bool = False,
    ) -> BrokerReceipt:
        orders = self._order_snapshot()
        matches = self._matching_orders(plan, orders["rows"], requested_shares)
        order_id_matches: list[dict[str, Any]] = []
        if expected_order_id:
            order_id_matches = [
                row
                for row in orders["rows"]
                if str(row.get("委托编号") or "").strip() == expected_order_id
            ]
            matches = [
                row for row in matches
                if str(row.get("委托编号") or "").strip() == expected_order_id
            ]
        elif baseline_order_ids is not None:
            matches = [
                row for row in matches
                if str(row.get("委托编号") or "").strip() not in baseline_order_ids
            ]
        locator = {
            **self._order_readback_locator(orders),
            "exact_order_match_count": len(matches),
            **(
                {"baseline_order_count": len(baseline_order_ids)}
                if baseline_order_ids is not None
                else {}
            ),
            "comparison": "code+side+price+quantity+new_order_id",
        }
        if len(matches) != 1:
            if allow_terminal_identity_mismatch and len(order_id_matches) == 1:
                mismatched = order_id_matches[0]
                normalized = _status(mismatched.get("状态说明"))
                filled = _integer(
                    mismatched.get("成交数量"),
                    field="ORDER_FILLED_QUANTITY",
                    blank_zero=True,
                )
                trades = self._query("today-trades")
                self._validate_order_trade_cross_readback(orders, trades)
                order_id_trades = [
                    row
                    for row in trades["rows"]
                    if not _is_cancel_trade_row(row)
                    and str(row.get("委托编号") or "").strip()
                    == expected_order_id
                ]
                if normalized == BrokerStatus.REJECTED and filled == 0 and not order_id_trades:
                    observed_price = _decimal(
                        mismatched.get("委托价格"), field="ORDER_PRICE"
                    )
                    expected_price = Decimal(str(plan.limit_price))
                    observed = {
                        "code": str(mismatched.get("证券代码") or "").strip(),
                        "side": _side(mismatched.get("买卖标志")),
                        "price": format(observed_price.normalize(), "f"),
                        "shares": _integer(
                            mismatched.get("委托数量"), field="ORDER_QUANTITY"
                        ),
                    }
                    expected = {
                        "code": plan.code.split(".", 1)[0],
                        "side": plan.side.upper(),
                        "price": format(expected_price.normalize(), "f"),
                        "shares": requested_shares,
                    }
                    if (
                        observed["code"] != expected["code"]
                        and observed["side"] == expected["side"]
                        and observed_price == expected_price
                        and observed["shares"] == expected["shares"]
                    ):
                        mismatch_proof = {
                            "kind": "acknowledged_order_id_terminal_identity_mismatch",
                            "order_id": expected_order_id,
                            "expected": expected,
                            "observed": observed,
                            "broker_status": str(mismatched.get("状态说明") or ""),
                            "zero_fill_proven": True,
                            "order_id_trade_match_count": 0,
                        }
                        return BrokerReceipt(
                            status=BrokerStatus.REJECTED,
                            order_id=expected_order_id,
                            receipt_mapping=False,
                            requested_shares=requested_shares,
                            filled_shares=0,
                            remaining_shares=requested_shares,
                            order_price=float(
                                _decimal(
                                    mismatched.get("委托价格"),
                                    field="ORDER_PRICE",
                                )
                            ),
                            active=False,
                            retry_allowed=False,
                            account_binding="proven",
                            locator_proof={
                                **locator,
                                "terminal_identity_mismatch": mismatch_proof,
                                "trade_match_count": 0,
                                "fill_observation_pending": False,
                            },
                            template_name="foundersc-native-ax",
                            reason="NATIVE_ACK_ORDER_ID_REJECTED_IDENTITY_MISMATCH",
                            error_code="NATIVE_ACK_ORDER_ID_REJECTED_IDENTITY_MISMATCH",
                            observed_at=_parse_timestamp(orders.get("observed_at")),
                            conclusive=True,
                            echoed=self._echo(plan, requested_shares),
                            field_readback={
                                "order_status": str(mismatched.get("状态说明") or ""),
                                "order_time": str(mismatched.get("委托时间") or ""),
                                "trade_match_count": 0,
                                "submitted": True,
                                "saved": True,
                                "started": True,
                            },
                        )
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                requested_shares=requested_shares,
                remaining_shares=requested_shares,
                receipt_mapping=False,
                account_binding="proven",
                locator_proof=locator,
                template_name="foundersc-native-ax",
                reason="NATIVE_EXACT_ORDER_DELTA_NOT_UNIQUE",
                error_code="NATIVE_EXACT_ORDER_DELTA_NOT_UNIQUE",
                conclusive=False,
                retry_allowed=False,
                echoed=self._echo(plan, requested_shares),
            )
        order = matches[0]
        if expected_order_time is not None and str(order.get("委托时间") or "").strip() != expected_order_time:
            raise FounderscNativeAXError("NATIVE_ORDER_SESSION_TIME_MISMATCH")
        order_id = str(order["委托编号"]).strip()
        filled = _integer(
            order.get("成交数量"), field="ORDER_FILLED_QUANTITY", blank_zero=True
        )
        normalized = _status(order.get("状态说明"))
        trades = self._query("today-trades")
        self._validate_order_trade_cross_readback(orders, trades)
        trade_matches = [
            row for row in trades["rows"]
            if not _is_cancel_trade_row(row)
            and str(row.get("委托编号") or "").strip() == order_id
            and str(row.get("证券代码") or "") == plan.code.split(".", 1)[0]
            and _side(row.get("买卖标志")) == plan.side.upper()
        ]
        trade_filled = sum(
            _integer(row.get("成交数量"), field="TRADE_QUANTITY")
            for row in trade_matches
        )
        if trade_filled > requested_shares or (filled and trade_filled != filled):
            raise FounderscNativeAXError("NATIVE_ORDER_TRADE_QUANTITY_MISMATCH")
        if trade_filled:
            filled = trade_filled
            # A positive fill does not reopen the cancelled remainder.
            if normalized not in {BrokerStatus.CANCELLED, BrokerStatus.UNKNOWN}:
                normalized = (
                    BrokerStatus.FILLED
                    if filled == requested_shares else BrokerStatus.PARTIAL
                )
        fill_price = None
        fill_notional = Decimal("0")
        if trade_matches:
            fill_notional = sum(
                _decimal(row.get("成交价格"), field="TRADE_PRICE")
                * _integer(row.get("成交数量"), field="TRADE_QUANTITY")
                for row in trade_matches
            )
            fill_price = (
                float(fill_notional / Decimal(filled)) if filled else None
            )
        conclusive = normalized != BrokerStatus.UNKNOWN
        return BrokerReceipt(
            status=normalized,
            order_id=order_id,
            receipt_mapping=True,
            requested_shares=requested_shares,
            filled_shares=filled,
            remaining_shares=requested_shares - filled,
            order_price=float(_decimal(order.get("委托价格"), field="ORDER_PRICE")),
            fill_price=fill_price,
            active=normalized in {
                BrokerStatus.ACCEPTED, BrokerStatus.PARTIAL
            },
            retry_allowed=False,
            account_binding="proven",
            locator_proof={
                **locator,
                "trade_match_count": len(trade_matches),
                "fill_observation_pending": not conclusive,
                "current_order_cumulative_fill_notional": str(fill_notional),
                "native_order_time": str(order.get("委托时间") or ""),
            },
            template_name="foundersc-native-ax",
            reason=(
                "native_exact_order_delta_and_trade_readback"
                if conclusive else "NATIVE_BROKER_STATUS_UNKNOWN"
            ),
            error_code=None if conclusive else "NATIVE_BROKER_STATUS_UNKNOWN",
            observed_at=_parse_timestamp(orders.get("observed_at")),
            conclusive=conclusive,
            echoed=self._echo(plan, requested_shares),
            field_readback={
                "order_status": str(order.get("状态说明") or ""),
                "order_time": str(order.get("委托时间") or ""),
                "trade_match_count": len(trade_matches),
                "submitted": True,
                "saved": True,
                "started": True,
            },
        )

    def _reconcile_prior_day_rows(
        self,
        plan: TradePlan,
        *,
        requested_shares: int,
        expected_order_id: str | None,
        baseline_order_ids: set[str] | None = None,
    ) -> BrokerReceipt:
        """Reconcile an exact prior-day order from refreshed native history.

        A prior-date 已报 row is not terminal, even with zero trades or holdings.
        Preserve its raw status; only explicit broker evidence releases the plan.
        """
        self.last_query_readbacks.clear()
        self.last_normalized_history_readbacks.clear()
        self._open_query_surface()
        observation = {"source": "native_helper", "kind": "historical_reconcile",
                       "trade_date": plan.trade_date}
        captures = {}
        documents = []
        for kind in ("history-orders", "history-trades"):
            capture = self._query(kind, history_trade_date=plan.trade_date)
            proof = history_query_evidence(capture, kind=kind, trade_date=plan.trade_date)
            captures[kind] = capture
            documents.append({"schema_version": "native-history-capture.v1", "kind": kind,
                              "observed_at": capture["observed_at"],
                              "requested_date": plan.trade_date,
                              "native_readback": self.last_query_readbacks[kind],
                              "normalized_readback": capture})
            observation[kind] = proof
            observation["observed_at"] = proof["observed_at"]
            if not proof["complete"]:
                return BrokerReceipt(
                    status=BrokerStatus.UNKNOWN, order_id=expected_order_id,
                    requested_shares=requested_shares, remaining_shares=requested_shares,
                    receipt_mapping=False, account_binding="proven",
                    locator_proof={"current_observation": observation,
                                   "history_capture_documents": documents,
                                   "history_query_complete": False},
                    template_name="foundersc-native-ax",
                    reason=proof["reason"], error_code=proof["reason"],
                    conclusive=False, retry_allowed=False,
                    observed_at=_parse_timestamp(capture["observed_at"]),
                    echoed=self._echo(plan, requested_shares),
                )
        orders, trades = captures["history-orders"], captures["history-trades"]
        positions = self._query("positions")
        compact_date = plan.trade_date.replace("-", "")
        bare = plan.code.split(".", 1)[0]
        expected_price = Decimal(str(plan.limit_price))
        order_rows = [
            row
            for row in orders["rows"]
            if str(row.get("委托日期") or "").strip() == compact_date
        ]
        trade_rows = [
            row
            for row in trades["rows"]
            if str(row.get("成交日期") or "").strip() == compact_date
        ]
        order_matches = [
            row
            for row in order_rows
            if str(row.get("证券代码") or "").strip() == bare
            and _side(row.get("买卖标志")) == plan.side.upper()
            and _decimal(row.get("委托价格"), field="ORDER_PRICE")
            == expected_price
            and _integer(row.get("委托数量"), field="ORDER_QUANTITY")
            == requested_shares
            and "撤" not in str(row.get("委托类别") or "")
        ]
        if expected_order_id is None and baseline_order_ids is not None:
            order_matches = [row for row in order_matches
                            if str(row.get("委托编号") or "").strip() not in baseline_order_ids]
        position = self._position_for(plan, positions["rows"])
        target_holding_shares = (
            _integer(position.get("证券数量"), field="POSITION_QUANTITY")
            if position else 0
        )
        locator: dict[str, Any] = {
            "current_observation": observation,
            "history_capture_documents": documents,
            "history_query_complete": True,
            "comparison": "trade_date+code+side+price+quantity+non_cancel_entrust",
            "exact_order_match_count": len(order_matches),
            "exact_trade_match_count": 0,
            "target_holding_shares": target_holding_shares,
            "historical_order_row_date": plan.trade_date,
            "historical_trade_row_date": plan.trade_date,
            "historical_order_date_filter": {
                "applied": False,
                "post_capture_filtered": True,
                "mode": "adapter_post_capture_exact_row_date",
                "start": plan.trade_date,
                "end": plan.trade_date,
                "input_count": len(orders["rows"]),
                "output_count": len(order_rows),
            },
            "historical_deal_date_filter": {
                "applied": False,
                "post_capture_filtered": True,
                "mode": "adapter_post_capture_exact_row_date",
                "start": plan.trade_date,
                "end": plan.trade_date,
                "input_count": len(trades["rows"]),
                "output_count": len(trade_rows),
            },
            "historical_order_observed_at": orders.get("observed_at"),
            "historical_trade_observed_at": trades.get("observed_at"),
            "position_observed_at": positions.get("observed_at"),
        }
        if len(order_matches) != 1:
            # A complete empty response is evidence about this query, not a
            # service rejection/cancellation. The original claim stays unknown.
            reason = ("NATIVE_HISTORICAL_ORDER_ABSENCE_OBSERVED" if not order_matches
                      else "NATIVE_HISTORICAL_EXACT_ORDER_NOT_UNIQUE")
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                order_id=expected_order_id,
                requested_shares=requested_shares,
                remaining_shares=requested_shares,
                receipt_mapping=False,
                account_binding="proven",
                locator_proof=locator,
                template_name="foundersc-native-ax",
                reason=reason,
                error_code=reason,
                conclusive=False,
                retry_allowed=False,
                echoed=self._echo(plan, requested_shares),
            )
        order = order_matches[0]
        native_order_id = str(order.get("委托编号") or "").strip()
        locator["native_order_id"] = native_order_id
        locator["historical_order_status"] = str(order.get("状态说明") or "")
        if expected_order_id is None:
            if (baseline_order_ids is None or native_order_id in baseline_order_ids
                    or re.fullmatch(r"\d{1,32}", native_order_id) is None):
                return BrokerReceipt(status=BrokerStatus.UNKNOWN, requested_shares=requested_shares,
                    remaining_shares=requested_shares, account_binding="proven", retry_allowed=False,
                    conclusive=False, locator_proof=locator,
                    reason="NATIVE_HISTORICAL_DURABLE_DELTA_UNPROVEN",
                    error_code="NATIVE_HISTORICAL_DURABLE_DELTA_UNPROVEN")
            expected_order_id = native_order_id
            locator["historical_baseline_exclusion_proven"] = True
        if native_order_id != expected_order_id:
            locator["order_id_mapping"] = "mismatch"
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                order_id=expected_order_id,
                requested_shares=requested_shares,
                remaining_shares=requested_shares,
                receipt_mapping=False,
                account_binding="proven",
                locator_proof=locator,
                template_name="foundersc-native-ax",
                reason="NATIVE_HISTORICAL_ORDER_ID_MISMATCH",
                error_code="NATIVE_HISTORICAL_ORDER_ID_MISMATCH",
                conclusive=False,
                retry_allowed=False,
                echoed=self._echo(plan, requested_shares),
            )
        locator["order_id_mapping"] = "exact"
        trade_matches = [
            row
            for row in trade_rows
            if not _is_cancel_trade_row(row)
            and str(row.get("证券代码") or "").strip() == bare
            and _side(row.get("买卖标志")) == plan.side.upper()
            and str(row.get("委托编号") or "").strip() == native_order_id
        ]
        locator.update({
            "exact_trade_match_count": len(trade_matches),
        })
        order_filled = _integer(
            order.get("成交数量"),
            field="ORDER_FILLED_QUANTITY",
            blank_zero=True,
        )
        trade_filled = sum(
            _integer(row.get("成交数量"), field="TRADE_QUANTITY")
            for row in trade_matches
        )
        if (
            trade_filled > requested_shares
            or order_filled > requested_shares
            or order_filled != trade_filled
        ):
            raise FounderscNativeAXError(
                "NATIVE_HISTORICAL_ORDER_TRADE_QUANTITY_MISMATCH"
            )
        normalized = _status(order.get("状态说明"))
        fill_price = None
        fill_notional = Decimal("0")
        if trade_filled:
            fill_notional = sum(
                _decimal(row.get("成交价格"), field="TRADE_PRICE")
                * _integer(row.get("成交数量"), field="TRADE_QUANTITY")
                for row in trade_matches
            )
            fill_price = float(fill_notional / Decimal(trade_filled))
            if normalized not in {BrokerStatus.CANCELLED, BrokerStatus.UNKNOWN}:
                normalized = (
                    BrokerStatus.FILLED
                    if trade_filled == requested_shares else BrokerStatus.PARTIAL
                )
        elif normalized == BrokerStatus.ACCEPTED:
            # A historical day-order row that still says 已报 is not a broker
            # terminal. Date/position inference must never manufacture a
            # CANCELLED state or release capital.
            normalized = BrokerStatus.UNKNOWN
        conclusive = normalized != BrokerStatus.UNKNOWN
        return BrokerReceipt(
            status=normalized,
            order_id=expected_order_id,
            receipt_mapping=conclusive,
            requested_shares=requested_shares,
            filled_shares=trade_filled,
            remaining_shares=requested_shares - trade_filled,
            order_price=float(_decimal(order.get("委托价格"), field="ORDER_PRICE")),
            fill_price=fill_price,
            active=normalized in {BrokerStatus.ACCEPTED, BrokerStatus.PARTIAL},
            retry_allowed=False,
            account_binding="proven",
            locator_proof={
                **locator,
                "current_order_cumulative_fill_notional": str(fill_notional),
            },
            template_name="foundersc-native-ax",
            reason=(
                "native_historical_order_and_trade_readback"
                if conclusive else "NATIVE_HISTORICAL_STATUS_UNPROVEN"
            ),
            error_code=None if conclusive else "NATIVE_HISTORICAL_STATUS_UNPROVEN",
            observed_at=_parse_timestamp(orders.get("observed_at")),
            conclusive=conclusive,
            echoed=self._echo(plan, requested_shares),
            field_readback={
                "native_order_id": native_order_id,
                "order_status": str(order.get("状态说明") or ""),
                "order_date": str(order.get("委托日期") or ""),
                "order_filled_shares": order_filled,
                "trade_filled_shares": trade_filled,
                "trade_match_count": len(trade_matches),
                "submitted": False,
                "saved": False,
                "started": False,
            },
        )

    @serialized_app_operation
    def submit(
        self,
        plan: TradePlan,
        claim_id: str,
        *,
        requested_shares: int | None = None,
    ) -> BrokerReceipt:
        shares = int(requested_shares or plan.shares)
        prepared = self._prepared.pop(plan.plan_id, None)
        if (
            not isinstance(prepared, dict)
            or prepared.get("plan_hash") != plan.plan_hash
            or prepared.get("shares") != shares
            or not isinstance(prepared.get("baseline_order_ids"), list)
            or not isinstance(prepared.get("baseline_locator_proof"), dict)
        ):
            return self._safe_rejection(
                plan,
                "NATIVE_DURABLE_CLAIM_HAS_NO_MATCHING_PREPARE",
                requested_shares=shares,
            )
        try:
            batch = self._batch_for(plan)
            if batch is not None:
                if plan.plan_id in batch["used"]:
                    raise FounderscNativeAXError("NATIVE_BATCH_PLAN_ALREADY_USED")
                batch["used"].add(plan.plan_id)
            payload = self.native.submit_prepared_order(
                code=plan.code,
                side=plan.side,
                price=plan.limit_price,
                quantity=shares,
                expected_fingerprint=self.expected_fund_account_fingerprint,
                explicitly_enabled=True,
            ).as_dict()
        except Exception as exc:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                locator_proof=dict(prepared["baseline_locator_proof"]),
                template_name="foundersc-native-ax",
                reason=f"NATIVE_SUBMIT_RESPONSE_UNKNOWN:{type(exc).__name__}",
                error_code="NATIVE_SUBMIT_RESPONSE_UNKNOWN",
                conclusive=False,
                retry_allowed=False,
                echoed=self._echo(plan, shares),
            )
        readback, matched = self._native_order_readback(plan, payload, shares)
        native_evidence = self._native_submit_evidence(payload)
        result_order_id = self._native_result_order_id(native_evidence)
        mismatch_cancelled = bool(
            str(payload.get("status") or "")
            == "submit_confirmation_identity_mismatch_cancelled"
            and matched
            and self._account_bound(payload)
            and readback.get("submitted") is False
            and readback.get("saved") is False
            and readback.get("started") is True
            and dict(payload.get("action") or {}).get("confirm_pressed") is False
            and dict(payload.get("action") or {}).get("succeeded") is False
        )
        if mismatch_cancelled:
            return self._safe_rejection(
                plan,
                "NATIVE_CONFIRMATION_IDENTITY_MISMATCH_BLOCKED",
                requested_shares=shares,
                field_readback={
                    **readback,
                    **native_evidence,
                    "submitted": False,
                    "saved": False,
                    "started": False,
                },
                locator_proof={
                    **prepared["baseline_locator_proof"],
                    **native_evidence,
                    "confirmation_identity_mismatch_cancelled": True,
                },
            )
        clicked = bool(
            str(payload.get("status") or "") == "submit_confirmed"
            and matched
            and self._account_bound(payload)
            and readback.get("submitted") is True
            and readback.get("saved") is True
            and readback.get("started") is True
        )
        if not clicked:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                order_id=result_order_id,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                locator_proof={
                    **prepared["baseline_locator_proof"],
                    **native_evidence,
                },
                template_name="foundersc-native-ax",
                reason="NATIVE_INITIAL_SUBMIT_OUTCOME_UNPROVEN",
                error_code="NATIVE_INITIAL_SUBMIT_OUTCOME_UNPROVEN",
                conclusive=False,
                retry_allowed=False,
                echoed=self._echo(plan, shares),
                field_readback={
                    **readback,
                    **native_evidence,
                    "submitted": None,
                    "saved": None,
                },
            )
        result = native_evidence["native_result_readback"]
        action = native_evidence["native_action"]
        if (batch is not None and result_order_id
                and result_order_id not in batch["order_ids"]
                and result.get("kind") == "submit"
                and result.get("status") == "submit_result_acknowledged"
                and result.get("acknowledgment_pressed") is True
                and action.get("attempted") is True
                and action.get("succeeded") is True
                and action.get("confirm_pressed") is True
                and action.get("requires_user_input") is False):
            batch["order_ids"].add(result_order_id)
            claim_hash = hashlib.sha256(str(claim_id).encode("utf-8")).hexdigest()
            return BrokerReceipt(
                status=BrokerStatus.ACCEPTED, order_id=result_order_id,
                strategy_id="NAX" + claim_hash[:16].upper(), receipt_mapping=True,
                requested_shares=shares, filled_shares=0, remaining_shares=shares,
                order_price=plan.limit_price, active=True, account_binding="proven",
                locator_proof={**prepared["baseline_locator_proof"], **native_evidence,
                               "acknowledgment_source": "native_success_notice",
                               "fill_observation_pending": True},
                template_name="foundersc-native-ax",
                reason="native_counter_acknowledged_fill_readback_pending",
                conclusive=True, retry_allowed=False, echoed=self._echo(plan, shares),
                field_readback={**readback, **native_evidence,
                                "native_claim_binding_sha256": claim_hash},
            )
        # A missing or suspect success notice uses the full, exact table path.
        # No cached account/baseline may survive an intervening grid read.
        if batch is not None:
            batch["expires"] = 0.0
        last: BrokerReceipt | None = None
        last_read_error: Exception | None = None
        for delay in self.reconcile_delays:
            if delay:
                time.sleep(delay)
            try:
                last = self._reconcile_rows(
                    plan,
                    requested_shares=shares,
                    baseline_order_ids=set(prepared["baseline_order_ids"]),
                    expected_order_id=result_order_id,
                )
            except Exception as exc:
                last_read_error = exc
                continue
            if last.receipt_mapping and last.order_id and last.conclusive:
                claim_hash = hashlib.sha256(str(claim_id).encode("utf-8")).hexdigest()
                return BrokerReceipt(
                    **{
                        **last.__dict__,
                        "strategy_id": "NAX" + claim_hash[:16].upper(),
                        "reason": "native_submit_mapped_by_exact_order_delta",
                        "locator_proof": {
                            **prepared["baseline_locator_proof"],
                            **last.locator_proof,
                            **native_evidence,
                        },
                        "field_readback": {
                            **last.field_readback,
                            **readback,
                            **native_evidence,
                            "native_claim_binding_sha256": claim_hash,
                            "submitted": True,
                            "saved": True,
                            "started": True,
                        },
                    }
                )
        return BrokerReceipt(
            status=BrokerStatus.UNKNOWN,
            order_id=result_order_id or (last.order_id if last else None),
            receipt_mapping=last.receipt_mapping if last else False,
            requested_shares=shares,
            filled_shares=last.filled_shares if last else 0,
            remaining_shares=last.remaining_shares if last else shares,
            order_price=plan.limit_price,
            account_binding="proven",
            locator_proof={
                **prepared["baseline_locator_proof"],
                **(last.locator_proof if last else {}),
                **native_evidence,
                **self._failed_read_evidence(last_read_error),
            },
            template_name="foundersc-native-ax",
            reason="NATIVE_SUBMIT_CLICKED_READBACK_UNPROVEN",
            error_code="NATIVE_SUBMIT_CLICKED_READBACK_UNPROVEN",
            conclusive=False,
            retry_allowed=False,
            echoed=self._echo(plan, shares),
            field_readback={
                **(last.field_readback if last else {}),
                **readback,
                **native_evidence,
                "submitted": True,
                "saved": False,
                "started": True,
            },
        )

    @serialized_app_operation
    def reconcile(self, plan: TradePlan, previous: dict[str, Any]) -> BrokerReceipt:
        self.last_query_readbacks.clear()
        self.last_normalized_history_readbacks.clear()
        locator = dict(previous.get("locator_proof") or {})
        native_action = dict(locator.get("native_action") or {})
        durable_mapped_order = bool(
            previous.get("broker_order_id")
            and previous.get("broker_strategy_id")
            and self._native_result_order_id(locator)
            == str(previous.get("broker_order_id"))
            and native_action.get("attempted") is True
            and native_action.get("succeeded") is True
            and native_action.get("confirm_pressed") is True
            and native_action.get("requires_user_input") is False
        )
        if not previous.get("cancel_claim_id") and previous.get("submit_claim_id") and (
            not previous.get("broker_strategy_id")
            or (
                previous.get("receipt_mapping") is not True
                and not durable_mapped_order
            )
        ):
            return self.recover(plan, previous)
        order_id = str(
            previous.get("broker_order_id") or previous.get("order_id") or ""
        ).strip()
        shares = int(previous.get("requested_shares") or plan.shares)
        if not order_id:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                template_name="foundersc-native-ax",
                reason="NATIVE_RECONCILE_ORDER_ID_MISSING_NO_RETRY",
                error_code="NATIVE_RECONCILE_ORDER_ID_MISSING_NO_RETRY",
                conclusive=False,
                retry_allowed=False,
            )
        try:
            now = self._clock().astimezone(ZoneInfo("Asia/Shanghai"))
            if plan.trade_date < now.date().isoformat():
                continuity_time = self._midnight_order_time(plan, previous, now)
                if continuity_time is not None:
                    return self._reconcile_rows(plan, requested_shares=shares,
                        expected_order_id=order_id, expected_order_time=continuity_time)
                return self._reconcile_prior_day_rows(
                    plan,
                    requested_shares=shares,
                    expected_order_id=order_id,
                )
            return self._reconcile_rows(
                plan,
                requested_shares=shares,
                expected_order_id=order_id,
            )
        except Exception as exc:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                order_id=order_id,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                template_name="foundersc-native-ax",
                locator_proof={
                    **self._failed_read_evidence(exc, include_history_captures=True),
                    "current_observation": {
                        "source": "native_reconcile_failure",
                        "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                        "trade_date": plan.trade_date,
                        "complete": False,
                    },
                },
                reason=f"NATIVE_RECONCILE_FAILED:{type(exc).__name__}",
                error_code="NATIVE_RECONCILE_FAILED_NO_RETRY",
                conclusive=False,
                retry_allowed=False,
            )

    @staticmethod
    def _midnight_order_time(plan: TradePlan, previous: dict[str, Any], now: datetime) -> str | None:
        """A still-current order cannot have been re-created later today.

        Require yesterday's durable popup and exact order clock, which is
        still ahead of today's wall clock. Once that clock can recur today,
        only dated historical evidence is valid; no generic ID-only fallback.
        """
        proof = previous.get("locator_proof") or {}
        popup = proof.get("native_result_readback") or {}
        submitted = _parse_timestamp(popup.get("observed_at"))
        order_id = str(previous.get("broker_order_id") or "")
        if (not previous.get("cancel_claim_id") or previous.get("account_binding") != "proven"
                or not previous.get("broker_strategy_id") or not submitted
                or str(popup.get("broker_order_id") or "") != order_id
                or submitted.astimezone(now.tzinfo).date().isoformat() != plan.trade_date
                or (now.date() - timedelta(days=1)).isoformat() != plan.trade_date):
            return None
        clock = str(proof.get("native_order_time") or "")
        if not clock:
            # Legacy failed read evidence already retained the exact row.
            rows = [row for row in proof.get("failed_native_rows", [])
                if isinstance(row, dict) and row.get("query_kind") == "today-orders"
                and str(row.get("委托编号") or "") == order_id]
            if len(rows) == 1:
                clock = str(rows[0].get("委托时间") or "")
        if re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d[0-5]\d", clock) and clock > now.strftime("%H%M%S"):
            return clock
        return None

    @staticmethod
    def cancel_attempt_proven_unperformed(previous: dict[str, Any]) -> bool:
        proof = previous.get("locator_proof") or {}
        return bool(previous.get("cancel_claim_id") and previous.get("broker_order_id")
            and previous.get("account_binding") == "proven"
            and proof.get("cancel_evidence_claim_id", previous.get("cancel_claim_id")) == previous.get("cancel_claim_id")
            and proof.get("cancel_helper_status") in {
                "cancel_target_not_unique", "cancel_controls_unproven",
            }
            and all(proof.get(key) is False for key in (
                "cancel_clicked", "cancel_click_proven", "cancel_confirmation_pressed")))

    @serialized_app_operation
    def cancel(self, plan: TradePlan, previous: dict[str, Any]) -> BrokerReceipt:
        """Cancel one exact mapped order with at most one broker-side click."""
        order_id = str(
            previous.get("broker_order_id") or previous.get("order_id") or ""
        ).strip()
        shares = int(previous.get("requested_shares") or plan.shares)
        strategy_id = str(
            previous.get("broker_strategy_id") or previous.get("strategy_id") or ""
        ).strip() or None
        if not order_id:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                template_name="foundersc-native-ax",
                reason="NATIVE_CANCEL_ORDER_ID_MISSING_NO_RETRY",
                error_code="NATIVE_CANCEL_ORDER_ID_MISSING_NO_RETRY",
                conclusive=False,
                retry_allowed=False,
            )
        prepared = self._prepared_cancels.pop(plan.plan_id, None)
        prepared_matches = bool(
            isinstance(prepared, dict)
            and prepared.get("plan_hash") == plan.plan_hash
            and prepared.get("order_id") == order_id
            and prepared.get("requested_shares") == shares
            and isinstance(prepared.get("current"), BrokerReceipt)
        )
        try:
            current = (
                prepared["current"]
                if prepared_matches
                else self._reconcile_rows(
                    plan,
                    requested_shares=shares,
                    expected_order_id=order_id,
                )
            )
        except Exception as exc:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                order_id=order_id,
                strategy_id=strategy_id,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                template_name="foundersc-native-ax",
                reason=f"NATIVE_CANCEL_PREFLIGHT_FAILED:{type(exc).__name__}",
                error_code="NATIVE_CANCEL_PREFLIGHT_FAILED_NO_RETRY",
                conclusive=False,
                retry_allowed=False,
            )
        current_status = current.normalized_status()
        if current_status in {
            BrokerStatus.CANCELLED,
            BrokerStatus.FILLED,
            BrokerStatus.REJECTED,
        }:
            return BrokerReceipt(
                **{
                    **current.__dict__,
                    "strategy_id": strategy_id,
                    "reason": "native_cancel_terminal_readback_no_click",
                }
            )
        if current_status not in {BrokerStatus.ACCEPTED, BrokerStatus.PARTIAL}:
            return BrokerReceipt(
                **{
                    **current.__dict__,
                    "status": BrokerStatus.UNKNOWN,
                    "strategy_id": strategy_id,
                    "reason": "NATIVE_CANCEL_PREFLIGHT_STATUS_UNPROVEN",
                    "error_code": "NATIVE_CANCEL_PREFLIGHT_STATUS_UNPROVEN",
                    "conclusive": False,
                    "retry_allowed": False,
                }
            )

        payload: dict[str, Any] = {}
        click_error: str | None = None
        try:
            if not (
                prepared_matches
                and prepared.get("cancel_surface_ready") is True
            ):
                self._open_cancel_surface()
            payload = self.native.cancel_order(
                order_id=order_id,
                code=plan.code,
                side=plan.side,
                price=plan.limit_price,
                quantity=shares,
                expected_fingerprint=self.expected_fund_account_fingerprint,
                explicitly_enabled=True,
            ).as_dict()
        except Exception as exc:
            click_error = type(exc).__name__
        cancel_readback = payload.get("cancel_readback")
        cancel_readback = (
            dict(cancel_readback) if isinstance(cancel_readback, dict) else {}
        )
        helper_status = str(payload.get("status") or "")
        result_readback = payload.get("result_readback")
        result_readback = (
            dict(result_readback) if isinstance(result_readback, dict) else {}
        )
        service_message_matched = bool(
            result_readback.get("kind") == "cancel"
            and result_readback.get("message_matched") is True
        )
        cancel_clicked = cancel_readback.get("cancel_clicked") is True
        try:
            selection_proof_mode = str(
                cancel_readback.get("selection_proof_mode") or ""
            )
            cancel_click_proven = bool(
                cancel_clicked
                and helper_status
                    in {
                        "cancel_clicked",
                        "cancel_confirmed",
                        "cancel_service_accepted",
                        "cancel_confirmation_pressed_result_unproven",
                        "cancel_confirmation_unproven",
                    }
                and cancel_readback.get("selection_proven") is True
                and selection_proof_mode in {
                    "exact_order_tuple",
                    "exact_numeric_tuple_bounded_side_suffix",
                }
                and cancel_readback.get("target_match_count") == 1
                and cancel_readback.get("cancel_control_count") == 1
                and cancel_readback.get("cancel_clicked") is True
                and str(cancel_readback.get("order_id") or "") == order_id
                and str(cancel_readback.get("code") or "")
                    == plan.code.split(".", 1)[0]
                and _side(cancel_readback.get("side")) == plan.side.upper()
                and _integer(
                    cancel_readback.get("quantity"), field="CANCEL_QUANTITY"
                ) == shares
                and _decimal(cancel_readback.get("price"), field="CANCEL_PRICE")
                    == Decimal(str(plan.limit_price))
            ) if cancel_readback else False
        except FounderscNativeAXError:
            cancel_click_proven = False
        cancel_locator_evidence = {
            "cancel_evidence_claim_id": previous.get("cancel_claim_id"),
            "cancel_helper_status": helper_status,
            "cancel_clicked": cancel_clicked,
            "cancel_click_proven": cancel_click_proven,
            "cancel_confirmation_pressed": (
                cancel_readback.get("confirmation_pressed") is True
            ),
            "cancel_selection_proof_mode": str(
                cancel_readback.get("selection_proof_mode") or ""
            ),
            "cancel_service_status": str(
                result_readback.get("status") or ""
            ),
            "cancel_service_message_matched": service_message_matched,
            "cancel_service_acknowledgment_pressed": (
                result_readback.get("acknowledgment_pressed") is True
            ),
        }

        last: BrokerReceipt | None = None
        last_read_error: Exception | None = None
        for delay in self.reconcile_delays:
            if delay:
                time.sleep(delay)
            try:
                last = self._reconcile_rows(
                    plan,
                    requested_shares=shares,
                    expected_order_id=order_id,
                )
            except Exception as exc:
                last_read_error = exc
                continue
            if last.normalized_status() == BrokerStatus.CANCELLED and last.conclusive:
                return BrokerReceipt(
                    **{
                        **last.__dict__,
                        "strategy_id": strategy_id,
                        "reason": "native_exact_order_cancelled_and_reconciled",
                        "locator_proof": {
                            **last.locator_proof,
                            **cancel_locator_evidence,
                        },
                        "field_readback": {
                            **last.field_readback,
                            **cancel_readback,
                            "cancel_clicked": cancel_clicked,
                            "cancel_click_proven": cancel_click_proven,
                        },
                    }
                )
            if last.normalized_status() in {
                BrokerStatus.FILLED,
                BrokerStatus.REJECTED,
            } and last.conclusive:
                return BrokerReceipt(
                    **{
                        **last.__dict__,
                        "strategy_id": strategy_id,
                        "reason": "native_cancel_raced_with_terminal_broker_state",
                        "locator_proof": {
                            **last.locator_proof,
                            **cancel_locator_evidence,
                        },
                        "field_readback": {
                            **last.field_readback,
                            **cancel_readback,
                            "cancel_clicked": cancel_clicked,
                            "cancel_click_proven": cancel_click_proven,
                        },
                    }
                )
        return BrokerReceipt(
            status=BrokerStatus.UNKNOWN,
            order_id=order_id,
            strategy_id=strategy_id,
            receipt_mapping=True,
            requested_shares=shares,
            filled_shares=last.filled_shares if last else current.filled_shares,
            remaining_shares=(
                last.remaining_shares if last else current.remaining_shares
            ),
            order_price=plan.limit_price,
            account_binding="proven",
            locator_proof={
                **(last.locator_proof if last else current.locator_proof),
                **cancel_locator_evidence,
                **self._failed_read_evidence(last_read_error),
            },
            template_name="foundersc-native-ax",
            reason=(
                "NATIVE_CANCEL_ACCEPTED_PENDING_READBACK"
                if service_message_matched else
                "NATIVE_CANCEL_CONFIRMATION_RESULT_UNPROVEN"
                if cancel_readback.get("confirmation_pressed") is True else
                "NATIVE_CANCEL_CLICKED_READBACK_UNPROVEN" if cancel_clicked else
                "NATIVE_CANCEL_OUTCOME_UNKNOWN:"
                f"{click_error or str(payload.get('status') or 'UNPROVEN')}"
            ),
            error_code="NATIVE_CANCEL_OUTCOME_UNKNOWN_NO_RETRY",
            conclusive=False,
            retry_allowed=False,
            echoed=self._echo(plan, shares),
            field_readback={
                **(last.field_readback if last else current.field_readback),
                **cancel_readback,
                "cancel_clicked": cancel_clicked,
                "cancel_click_proven": cancel_click_proven,
                "cancel_service_status": str(
                    result_readback.get("status") or ""
                ),
                "cancel_service_message_matched": service_message_matched,
            },
        )

    def _recover_server_rejection(self, plan: TradePlan, previous: dict[str, Any]) -> BrokerReceipt | None:
        read = getattr(self.native, "read_submit_rejection", None)
        if not callable(read) or previous.get("broker_order_id") or previous.get("filled_shares"):
            return None
        claim = str(previous.get("submit_claim_id") or "")
        if not claim or previous.get("submit_chain_uncertain") is not True:
            return None
        locator = dict(previous.get("locator_proof") or {})
        proof = dict(locator.get("server_rejection") or {})
        persisted = bool(proof.get("kind") == "server_closed"
            and proof.get("plan_hash") == plan.plan_hash
            and proof.get("submit_claim_id") == claim
            and proof.get("tuple_proven") is True
            and _parse_timestamp(proof.get("observed_at")) is not None)
        from .bounded_readback import known_rejection_ack_allowed
        payload = read(code=plan.code, side=plan.side, price=plan.limit_price,
            quantity=plan.shares, expected_fingerprint=self.expected_fund_account_fingerprint,
            acknowledge=persisted and known_rejection_ack_allowed()).as_dict()
        result = dict(payload.get("result_readback") or {})
        fields, matched = self._native_order_readback(plan, payload, plan.shares)
        proven = bool(matched and self._account_bound(payload)
            and result.get("status") == "server_closed_rejection"
            and result.get("message_matched") is True
            and not result.get("broker_order_id"))
        if not persisted and not proven:
            return None
        if not persisted:
            proof = {"kind": "server_closed", "plan_hash": plan.plan_hash,
                "submit_claim_id": claim, "tuple_proven": True,
                "observed_at": result.get("observed_at")}
        # The first call only captures evidence. Execution persists it as UNKNOWN
        # before a subsequent call can dismiss this non-transactional notice.
        acknowledged = persisted and proven and result.get("acknowledgment_pressed") is True
        # If the notice disappeared after a process interruption, its durable
        # exact-tuple rejection remains valid; never acknowledge another dialog.
        absent = (persisted and self._account_bound(payload)
                  and payload.get("status") == "submit_rejection_unproven")
        terminal = acknowledged or absent
        return BrokerReceipt(status=BrokerStatus.REJECTED if terminal else BrokerStatus.UNKNOWN,
            requested_shares=plan.shares, remaining_shares=plan.shares,
            account_binding="proven" if self._account_bound(payload) else "unproven",
            active=False, conclusive=terminal, retry_allowed=False,
            template_name="foundersc-native-ax", echoed=self._echo(plan, plan.shares),
            reason="NATIVE_SERVER_CLOSED_REJECTED" if terminal else "NATIVE_SERVER_REJECTION_CAPTURED",
            locator_proof={**self._durable_baseline_locator(locator), "server_rejection": proof},
            field_readback={"submitted": False, "saved": False, "started": False,
                            "rejection_acknowledged": acknowledged})

    @serialized_app_operation
    def recover(self, plan: TradePlan, previous: dict[str, Any]) -> BrokerReceipt:
        """Recover an unknown submit only from its durable pre-submit delta."""
        current = self._clock().astimezone(ZoneInfo("Asia/Shanghai"))
        prior_day_recovery = plan.trade_date < current.date().isoformat()
        # A current notice cannot prove an unrelated prior-date submit. Only
        # already persisted exact-claim rejection evidence may finish that path.
        has_persisted_rejection = bool((previous.get("locator_proof") or {}).get("server_rejection"))
        rejection = (self._recover_server_rejection(plan, previous)
                     if not prior_day_recovery or has_persisted_rejection else None)
        if rejection is not None:
            return rejection
        shares = int(previous.get("requested_shares") or plan.shares)
        claim_id = str(previous.get("submit_claim_id") or "").strip()
        raw_order_id = str(
            previous.get("broker_order_id") or previous.get("order_id") or ""
        ).strip()
        expected_order_id = (
            raw_order_id if re.fullmatch(r"\d{1,32}", raw_order_id) else None
        )
        locator = previous.get("locator_proof")
        locator = dict(locator) if isinstance(locator, dict) else {}
        baseline_locator = self._durable_baseline_locator(locator)
        raw_baseline = locator.get("baseline_order_ids")
        baseline_ids: list[str] | None = (
            [str(item).strip() for item in raw_baseline]
            if isinstance(raw_baseline, list) else []
        )
        context_proven = bool(
            previous.get("submit_chain_uncertain") is True
            and claim_id
            and isinstance(raw_baseline, list)
            and len(baseline_ids) == len(set(baseline_ids))
            and all(re.fullmatch(r"\d{1,32}", item) for item in baseline_ids)
            and locator.get("baseline_order_count") == len(baseline_ids)
            and _parse_timestamp(locator.get("baseline_observed_at")) is not None
        )
        if prior_day_recovery and context_proven:
            baseline_time = _parse_timestamp(locator['baseline_observed_at'])
            context_proven = (baseline_time.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
                == plan.trade_date and shares == plan.shares)
        native_result = dict(locator.get("native_result_readback") or {})
        native_action = dict(locator.get("native_action") or {})
        terminal_identity_mismatch_allowed = bool(
            expected_order_id
            and native_result.get("kind") == "submit"
            and native_result.get("status") == "submit_result_acknowledged"
            and native_result.get("message_matched") is True
            and native_result.get("acknowledgment_pressed") is True
            and str(native_result.get("broker_order_id") or "").strip()
            == expected_order_id
            and native_action.get("attempted") is True
            and native_action.get("succeeded") is True
            and native_action.get("confirm_pressed") is True
            and native_action.get("requires_user_input") is False
        )
        if not context_proven:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                locator_proof=baseline_locator,
                template_name="foundersc-native-ax",
                reason="NATIVE_RECOVERY_DURABLE_CONTEXT_UNPROVEN",
                error_code="NATIVE_RECOVERY_DURABLE_CONTEXT_UNPROVEN_NO_RETRY",
                conclusive=False,
                retry_allowed=False,
            )
        recovered: BrokerReceipt | None = None
        last_error: Exception | None = None
        read_attempts = 0
        continuity_time = self._midnight_order_time(plan, previous, current) if prior_day_recovery else None
        historical = prior_day_recovery and continuity_time is None
        # A proved historical query is one bounded read, not repeated current-day
        # delta polling. Incomplete/absent results retain the exact original claim.
        for delay in ((0.0,) if historical else self.reconcile_delays or (0.0,)):
            if delay:
                time.sleep(delay)
            read_attempts += 1
            try:
                candidate = (self._reconcile_prior_day_rows(plan, requested_shares=shares,
                    expected_order_id=expected_order_id, baseline_order_ids=set(baseline_ids))
                    if historical else self._reconcile_rows(
                        plan, requested_shares=shares, baseline_order_ids=set(baseline_ids),
                        expected_order_id=expected_order_id,
                        **({"expected_order_time": continuity_time} if continuity_time is not None else {}),
                        allow_terminal_identity_mismatch=terminal_identity_mismatch_allowed))
            except Exception as exc:
                last_error = exc
                continue
            recovered = candidate
            if (
                candidate.order_id
                and candidate.conclusive
                and (
                    candidate.receipt_mapping is True
                    or isinstance(
                        candidate.locator_proof.get("terminal_identity_mismatch"),
                        dict,
                    )
                )
            ):
                break
        if recovered is None:
            return BrokerReceipt(
                status=BrokerStatus.UNKNOWN,
                requested_shares=shares,
                remaining_shares=shares,
                account_binding="proven",
                locator_proof={
                    **baseline_locator,
                    "recovery_read_attempts": read_attempts,
                    "recovery_expected_order_id": expected_order_id,
                    **self._failed_read_evidence(last_error, include_history_captures=historical),
                },
                template_name="foundersc-native-ax",
                reason=(
                    "NATIVE_RECOVERY_READBACK_FAILED:"
                    f"{type(last_error).__name__ if last_error else 'Unavailable'}"
                ),
                error_code="NATIVE_RECOVERY_READBACK_FAILED_NO_RETRY",
                conclusive=False,
                retry_allowed=False,
            )
        recovered = BrokerReceipt(
            **{
                **recovered.__dict__,
                "locator_proof": {
                    **baseline_locator,
                    **recovered.locator_proof,
                    "recovery_read_attempts": read_attempts,
                    "recovery_expected_order_id": expected_order_id,
                    "recovery_actions": "native_readback_only",
                },
            }
        )
        terminal_identity_mismatch = recovered.locator_proof.get(
            "terminal_identity_mismatch"
        )
        specially_terminal = bool(
            isinstance(terminal_identity_mismatch, dict)
            and recovered.normalized_status() == BrokerStatus.REJECTED
            and recovered.order_id == expected_order_id
            and recovered.conclusive
        )
        if not (
            recovered.order_id
            and recovered.conclusive
            and (recovered.receipt_mapping is True or specially_terminal)
        ):
            return recovered
        claim_hash = hashlib.sha256(claim_id.encode("utf-8")).hexdigest()
        return BrokerReceipt(
            **{
                **recovered.__dict__,
                "strategy_id": "NAX" + claim_hash[:16].upper(),
                "reason": (
                    "native_acknowledged_wrong_identity_order_terminally_rejected"
                    if specially_terminal
                    else ("native_unknown_submit_recovered_by_durable_historical_exact_order_delta"
                          if historical else "native_unknown_submit_recovered_by_durable_exact_order_delta")
                ),
                "locator_proof": {
                    **recovered.locator_proof,
                    "recovery_mode": (
                        "acknowledged_order_id_terminal_identity_mismatch"
                        if specially_terminal
                        else ("durable_historical_exact_order_delta" if historical else "durable_exact_order_delta")
                    ),
                },
                "field_readback": {
                    **recovered.field_readback,
                    "native_claim_binding_sha256": claim_hash,
                    "submitted": True,
                    "saved": True,
                    "started": True,
                },
            }
        )

    @serialized_app_operation
    def read_live_allocation_facts(
        self,
        *,
        trade_date: str,
        settled_nav: float,
        current_open_exposure: float,
        capital_basis_source: str,
        capital_basis_receipt_sha256: str | None = None,
        expected_fund_account_fingerprint: str,
        logical_account_id: str = "primary",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        capsule, recovery = self._bounded_read_recovery(
            lambda: self._read_live_allocation_facts_once(
                trade_date=trade_date,
                settled_nav=settled_nav,
                current_open_exposure=current_open_exposure,
                capital_basis_source=capital_basis_source,
                capital_basis_receipt_sha256=capital_basis_receipt_sha256,
                expected_fund_account_fingerprint=(
                    expected_fund_account_fingerprint
                ),
                logical_account_id=logical_account_id,
                now=now,
            ),
            reset_query_surface=self._reset_query_surface_for_read_retry,
        )
        capsule.pop("allocation_capsule_sha256", None)
        capsule["read_recovery"] = recovery
        capsule["allocation_capsule_sha256"] = hashlib.sha256(
            json.dumps(
                capsule,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        return capsule

    def _read_live_allocation_facts_once(
        self,
        *,
        trade_date: str,
        settled_nav: float,
        current_open_exposure: float,
        capital_basis_source: str,
        capital_basis_receipt_sha256: str | None = None,
        expected_fund_account_fingerprint: str,
        logical_account_id: str = "primary",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        nav = float(settled_nav)
        exposure = float(current_open_exposure)
        if not math.isfinite(nav) or nav <= 0:
            raise ValueError("LIVE_BOOK_B_SETTLED_NAV_INVALID")
        if not math.isfinite(exposure) or exposure < 0 or exposure > nav:
            raise ValueError("LIVE_BOOK_B_OPEN_EXPOSURE_INVALID")
        if capital_basis_source not in {
            "initial_book_b_capital",
            "broker_reconciled_book_b_nav",
        }:
            raise ValueError("LIVE_BOOK_B_CAPITAL_BASIS_UNPROVEN")
        basis_receipt = str(capital_basis_receipt_sha256 or "").strip().lower()
        if capital_basis_source == "broker_reconciled_book_b_nav" and re.fullmatch(
            r"[0-9a-f]{64}", basis_receipt
        ) is None:
            raise ValueError("LIVE_BOOK_B_CAPITAL_BASIS_RECEIPT_UNPROVEN")
        if capital_basis_source == "initial_book_b_capital" and basis_receipt:
            raise ValueError("LIVE_BOOK_B_CAPITAL_BASIS_RECEIPT_UNEXPECTED")
        if logical_account_id != "primary":
            raise FounderscNativeAXError("LIVE_ALLOCATION_ACCOUNT_MISMATCH")
        if str(expected_fund_account_fingerprint or "").strip() != (
            self.expected_fund_account_fingerprint
        ):
            raise FounderscNativeAXError("LIVE_ALLOCATION_ACCOUNT_BINDING_UNPROVEN")
        self._open_query_surface()
        positions = self._query("positions")
        summary = positions.get("summary_values")
        summary = dict(summary) if isinstance(summary, dict) else {}
        required = {"资产", "股票市值", "余额", "可用", "可取"}
        if not required.issubset(summary):
            raise FounderscNativeAXError("LIVE_ALLOCATION_SUMMARY_UNPROVEN")
        total_assets = _decimal(summary["资产"], field="TOTAL_ASSETS")
        securities = _decimal(summary["股票市值"], field="SECURITIES_VALUE")
        balance = _decimal(summary["余额"], field="CASH_BALANCE")
        available = _decimal(summary["可用"], field="AVAILABLE_CASH")
        withdrawable = _decimal(summary["可取"], field="WITHDRAWABLE_CASH")
        if (
            total_assets <= 0
            or securities < 0
            or balance < 0
            or available < 0
            or withdrawable < 0
        ):
            raise FounderscNativeAXError("LIVE_ALLOCATION_VALUES_INVALID")
        reservation_snapshot = None
        asset_equation_cash_field = "cash_balance"
        if balance + securities != total_assets:
            # Mixed-account pending buys can make this APP display net available
            # cash in total assets. Require the full, independently reconciled
            # snapshot; never infer reservations from a summary difference.
            reservation_snapshot = self._read_live_account_snapshot_once(
                trade_date=trade_date,
                expected_fund_account_fingerprint=expected_fund_account_fingerprint,
                logical_account_id=logical_account_id,
                now=now,
            )
            if not reservation_snapshot.get("cash_reservation_evidence"):
                raise FounderscNativeAXError("LIVE_ALLOCATION_ASSET_EQUATION_FAILED")
            positions = reservation_snapshot["tables"]["positions"]
            summary = positions["summary_values"]
            total_assets = _decimal(summary["资产"], field="TOTAL_ASSETS")
            securities = _decimal(summary["股票市值"], field="SECURITIES_VALUE")
            balance = _decimal(summary["余额"], field="CASH_BALANCE")
            available = _decimal(summary["可用"], field="AVAILABLE_CASH")
            withdrawable = _decimal(summary["可取"], field="WITHDRAWABLE_CASH")
            asset_equation_cash_field = "available_cash"
        if available > balance:
            raise FounderscNativeAXError(
                "LIVE_ALLOCATION_AVAILABLE_EXCEEDS_BALANCE"
            )
        if withdrawable > available:
            raise FounderscNativeAXError(
                "LIVE_ALLOCATION_WITHDRAWABLE_EXCEEDS_AVAILABLE"
            )
        position_value = sum(
            _decimal(row.get("最新市值"), field="POSITION_VALUE")
            for row in positions["rows"]
        )
        if abs(position_value - securities) > Decimal("0.10"):
            raise FounderscNativeAXError("LIVE_ALLOCATION_POSITION_SUM_FAILED")
        observed_at = _parse_timestamp(
            reservation_snapshot["observed_at"] if reservation_snapshot
            else positions.get("observed_at")
        )
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise ValueError("LIVE_ALLOCATION_NOW_NOT_TZ_AWARE")
        if observed_at is None:
            raise FounderscNativeAXError("LIVE_ALLOCATION_OBSERVED_AT_UNPROVEN")
        china = ZoneInfo("Asia/Shanghai")
        if observed_at.astimezone(china).date().isoformat() != str(trade_date)[:10]:
            raise FounderscNativeAXError("LIVE_ALLOCATION_OBSERVED_DATE_MISMATCH")
        age = (current.astimezone(timezone.utc) - observed_at.astimezone(timezone.utc)).total_seconds()
        if age < -30 or age > 300:
            raise FounderscNativeAXError("LIVE_ALLOCATION_RECEIPT_STALE")
        binding_hash = hashlib.sha256(
            self.expected_fund_account_fingerprint.encode("utf-8")
        ).hexdigest()
        values = {
            "总资产": float(total_assets),
            "证券市值": float(securities),
            "资金余额": float(balance),
            "可用资金": float(available),
            "可取资金": float(withdrawable),
        }
        safe_receipt = {
            "template_name": "foundersc-native-ax/query",
            "template_version": NATIVE_HELPER_MIN_VERSION,
            "status": "allocation_reconciled",
            "trade_date": str(trade_date)[:10],
            "environment": "live",
            "logical_account_id": logical_account_id,
            "account_binding": "proven",
            "fund_account_binding_sha256": binding_hash,
            "observed_at": observed_at.isoformat(),
            "asset_equation_cash_field": asset_equation_cash_field,
            "allocation_summary": {"complete": True, "values": values},
        }
        if reservation_snapshot is not None:
            safe_receipt["reservation_snapshot"] = reservation_snapshot
        receipt_hash = hashlib.sha256(
            json.dumps(
                safe_receipt,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        capsule = {
            "trade_date": str(trade_date)[:10],
            "environment": "live",
            "logical_account_id": logical_account_id,
            "account_binding": "proven",
            "fund_account_binding_sha256": binding_hash,
            "settled_nav": nav,
            "available_cash": float(available),
            "cash_balance": float(balance),
            "withdrawable_cash": float(withdrawable),
            "asset_equation_cash_field": asset_equation_cash_field,
            "current_open_exposure": exposure,
            "capital_basis_source": capital_basis_source,
            "capital_basis_receipt_sha256": basis_receipt or None,
            "broker_total_assets": float(total_assets),
            "broker_securities_market_value": float(securities),
            "source": "foundersc_native_app",
            "broker_observed_at": observed_at.isoformat(),
            "broker_receipt": safe_receipt,
            "broker_receipt_sha256": receipt_hash,
        }
        capsule["allocation_capsule_sha256"] = hashlib.sha256(
            json.dumps(
                capsule,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        return capsule

    @serialized_app_operation
    def read_live_account_snapshot(
        self,
        *,
        trade_date: str,
        expected_fund_account_fingerprint: str,
        logical_account_id: str = "primary",
        now: datetime | None = None,
        max_age_seconds: float = 300.0,
    ) -> dict[str, Any]:
        snapshot, recovery = self._bounded_read_recovery(
            lambda: self._read_live_account_snapshot_once(
                trade_date=trade_date,
                expected_fund_account_fingerprint=(
                    expected_fund_account_fingerprint
                ),
                logical_account_id=logical_account_id,
                now=now,
                max_age_seconds=max_age_seconds,
            ),
            reset_query_surface=self._reset_query_surface_for_read_retry,
        )
        snapshot.pop("snapshot_sha256", None)
        snapshot["read_recovery"] = recovery
        snapshot["snapshot_sha256"] = hashlib.sha256(
            json.dumps(
                snapshot,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        return snapshot

    def _read_live_account_snapshot_once(
        self,
        *,
        trade_date: str,
        expected_fund_account_fingerprint: str,
        logical_account_id: str = "primary",
        now: datetime | None = None,
        max_age_seconds: float = 300.0,
    ) -> dict[str, Any]:
        """Return three row tables plus the positions-embedded funds summary.

        This is the read-only lifecycle port used after the transaction layer.
        It exposes no prepare/submit/cancel operation and reuses the same strict
        native table validators as exact-order reconciliation. The unstable
        standalone funds page is diagnostic-only and is never required here.
        """
        if logical_account_id != "primary":
            raise FounderscNativeAXError("LIVE_ACCOUNT_SNAPSHOT_ACCOUNT_MISMATCH")
        if str(expected_fund_account_fingerprint or "").strip() != (
            self.expected_fund_account_fingerprint
        ):
            raise FounderscNativeAXError(
                "LIVE_ACCOUNT_SNAPSHOT_ACCOUNT_BINDING_UNPROVEN"
            )
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise ValueError("LIVE_ACCOUNT_SNAPSHOT_NOW_NOT_TZ_AWARE")
        self._open_query_surface()
        kinds = ("positions", "today-orders", "today-trades")
        readbacks = {kind: self._query(kind) for kind in kinds}
        self._validate_order_trade_cross_readback(
            readbacks["today-orders"], readbacks["today-trades"]
        )

        china = ZoneInfo("Asia/Shanghai")
        observed_values: list[datetime] = []
        tables: dict[str, dict[str, Any]] = {}
        for kind in kinds:
            readback = readbacks[kind]
            observed = _parse_timestamp(readback.get("observed_at"))
            if observed is None:
                raise FounderscNativeAXError(
                    f"LIVE_ACCOUNT_SNAPSHOT_{kind.upper()}_TIME_UNPROVEN"
                )
            if observed.astimezone(china).date().isoformat() != str(trade_date)[:10]:
                raise FounderscNativeAXError(
                    f"LIVE_ACCOUNT_SNAPSHOT_{kind.upper()}_DATE_MISMATCH"
                )
            age = (
                current.astimezone(timezone.utc)
                - observed.astimezone(timezone.utc)
            ).total_seconds()
            if age < -30 or age > float(max_age_seconds):
                raise FounderscNativeAXError(
                    f"LIVE_ACCOUNT_SNAPSHOT_{kind.upper()}_STALE"
                )
            observed_values.append(observed)
            table = {
                "kind": kind,
                "rows": [dict(row) for row in readback["rows"]],
                "row_count": len(readback["rows"]),
                "observed_at": observed.isoformat(),
                "targeted_reread_used": bool(
                    readback.get("targeted_reread_used")
                ),
                "bounded_order_readback_used": bool(
                    readback.get("bounded_order_readback_used")
                ),
                "bounded_zero_fill_normalizations": list(readback.get("bounded_zero_fill_normalizations") or []),
            }
            if kind == "positions":
                table["summary_values"] = dict(
                    readback.get("summary_values") or {}
                )
            tables[kind] = table

        summary = tables["positions"].get("summary_values") or {}
        required = {"资产", "股票市值", "可用", "余额", "可取"}
        if not required.issubset(summary):
            raise FounderscNativeAXError("LIVE_ACCOUNT_SNAPSHOT_SUMMARY_UNPROVEN")
        total_assets = _decimal(summary["资产"], field="TOTAL_ASSETS")
        securities = _decimal(summary["股票市值"], field="SECURITIES_VALUE")
        available = _decimal(summary["可用"], field="AVAILABLE_CASH")
        balance = _decimal(summary["余额"], field="CASH_BALANCE")
        withdrawable = _decimal(summary["可取"], field="WITHDRAWABLE_CASH")
        if (
            total_assets <= 0
            or securities < 0
            or available < 0
            or balance < 0
            or withdrawable < 0
        ):
            raise FounderscNativeAXError("LIVE_ACCOUNT_SNAPSHOT_VALUES_INVALID")
        asset_equation_cash_field = _asset_equation_cash_field(
            total_assets=total_assets,
            securities=securities,
            balance=balance,
            available=available,
            withdrawable=withdrawable,
            reason_prefix="LIVE_ACCOUNT_SNAPSHOT",
        )
        if asset_equation_cash_field == "available_cash":
            trade_rows = tables["today-trades"]["rows"]
            if available > balance and not _same_day_sell_fill_proven(trade_rows):
                raise FounderscNativeAXError(
                    "LIVE_ACCOUNT_SNAPSHOT_AVAILABLE_CASH_SELL_UNPROVEN"
                )
            if (balance > available and not _same_day_buy_fill_proven(trade_rows)
                    and not pending_buy_reservation_evidence(
                        tables["today-orders"]["rows"], balance=balance, available=available)):
                raise FounderscNativeAXError(
                    "LIVE_ACCOUNT_SNAPSHOT_AVAILABLE_CASH_BUY_UNPROVEN"
                )
        position_value = sum(
            _decimal(row.get("最新市值"), field="POSITION_VALUE")
            for row in tables["positions"]["rows"]
        )
        if position_value != securities:
            raise FounderscNativeAXError(
                "LIVE_ACCOUNT_SNAPSHOT_POSITION_SUM_FAILED"
            )
        # Use the oldest table time so downstream freshness remains
        # conservative when the three row-table reads span several seconds.
        body = {
            "schema_version": 1,
            "status": "account_snapshot_reconciled",
            "trade_date": str(trade_date)[:10],
            "environment": "live",
            "logical_account_id": logical_account_id,
            "account_binding": "proven",
            "fund_account_binding_sha256": hashlib.sha256(
                self.expected_fund_account_fingerprint.encode("utf-8")
            ).hexdigest(),
            "source": "foundersc_native_app",
            "observed_at": min(observed_values).isoformat(),
            "cash_reservation_evidence": pending_buy_reservation_evidence(
                tables["today-orders"]["rows"], balance=balance, available=available
            ) if asset_equation_cash_field == "available_cash" else None,
            "broker_summary": {
                "total_assets": float(total_assets),
                "securities_market_value": float(securities),
                "available_cash": float(available),
                "cash_balance": float(balance),
                "withdrawable_cash": float(withdrawable),
                "asset_equation_cash_field": asset_equation_cash_field,
            },
            "funds_summary": {
                "source": "positions_summary",
                "total_assets": float(total_assets),
                "securities_market_value": float(securities),
                "available_cash": float(available),
                "cash_balance": float(balance),
                "withdrawable_cash": float(withdrawable),
                "asset_equation_cash_field": asset_equation_cash_field,
            },
            "tables": tables,
        }
        body["snapshot_sha256"] = hashlib.sha256(
            json.dumps(
                body,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        return body


__all__ = [
    "FounderscNativeAXBrokerAdapter",
    "NATIVE_APP_ROUTE",
    "NATIVE_ORDER_ADAPTER_PROMOTED",
    "NATIVE_ORDER_ROUTE_NOT_PROMOTED",
]
