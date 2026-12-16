"""Bounded transport recovery inside the original morning outbox attempt."""
from __future__ import annotations

import copy
import json
import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable

import requests

from .decisions import DecisionError
from .household import LiangHuiMcpError
from .morning_snapshot import (
    HASH_FIELDS, MAILBOX_BY_MODE, TZ, MorningSnapshotError, validate_snapshot_message,
)

SEND = "send_mailbox_message"
GET = "get_mailbox_message"
_IDENTITY = ("mailbox_id", "message_id", "message_type", "schema_version", "content_sha256")
_METADATA = ("family_id", "created_at", "created_by")


def is_morning_mailbox(arguments: dict) -> bool:
    return arguments.get("mailbox_id") in MAILBOX_BY_MODE.values()


def validate_rpc_response(payload: Any) -> None:
    """Only the matching structured provider error can establish absence."""
    if (not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0"
            or type(payload.get("id")) is not int or payload["id"] != 1
            or ("error" in payload) == ("result" in payload)):
        raise DecisionError("MORNING_MAILBOX_RPC_UNPROVEN")
    if "error" in payload:
        error = payload["error"]
        if (not isinstance(error, dict) or not isinstance(error.get("data"), dict)
                or not isinstance(error.get("message"), str)
                or type(error.get("code")) is not int):
            raise DecisionError("MORNING_MAILBOX_ERROR_UNPROVEN")
        if error["data"].get("code") == "NOT_FOUND" and error["code"] != -32004:
            raise DecisionError("MORNING_MAILBOX_ABSENCE_UNPROVEN")
    elif not isinstance(payload["result"], dict) or payload["result"].get("isError"):
        raise DecisionError("MORNING_MAILBOX_RESULT_UNPROVEN")


def _now() -> datetime:
    return datetime.now(TZ)


def _validate_receipt(receipt: Any, original: dict) -> None:
    if (not isinstance(receipt, dict) or receipt.get("operation") != SEND
            or type(receipt.get("schema_version")) is not int
            or any(receipt.get(k) != original[k] for k in _IDENTITY)
            or any(not isinstance(receipt.get(k), str) or not receipt[k].strip()
                   for k in _METADATA)
            or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", receipt["created_at"])):
        raise DecisionError("MORNING_SEND_RECEIPT_UNPROVEN")


def _readback(value: Any, original: dict) -> dict:
    """Project provider metadata only. No receiver ACK or creation claim."""
    if (not isinstance(value, dict) or value.get("status") not in ("pending", "acked")
            or any(value.get(k) != v for k, v in original.items())):
        raise DecisionError("MORNING_SEND_READBACK_CONFLICT")
    validate_snapshot_message(value, expected_mode=original["payload"]["mode"])
    receipt = {"operation": SEND, **{k: value.get(k) for k in _IDENTITY + _METADATA}}
    _validate_receipt(receipt, original)
    return {"outcome": "already_present", "receipt": receipt}


def _transient(error: DecisionError) -> bool:
    if isinstance(error, LiangHuiMcpError):
        return error.code in ("UPSTREAM_ERROR", "RATE_LIMITED")
    cause = error.__cause__
    if isinstance(cause, requests.HTTPError) and cause.response is not None:
        return cause.response.status_code in (408, 429, 500, 502, 503, 504)
    return isinstance(cause, (requests.Timeout, requests.ConnectionError, TimeoutError,
                              ConnectionError, json.JSONDecodeError, requests.exceptions.JSONDecodeError))


def send_snapshot(call_once: Callable[..., Any], arguments: dict) -> dict:
    """One initial send, exact GET on ambiguity, one retry after proven absence.

    A second ambiguous send gets a final read only. The outbox retains ownership
    of any unresolved attempt. No scheduling, persistence or ACK happens here.
    """
    original = copy.deepcopy(arguments)
    mode = next((key for key, mailbox in MAILBOX_BY_MODE.items()
                 if mailbox == original.get("mailbox_id")), None)
    if mode is None:
        raise DecisionError("MORNING_SEND_MAILBOX_INVALID")
    try:
        validate_snapshot_message(original, expected_mode=mode)
    except MorningSnapshotError as exc:
        raise DecisionError("MORNING_SEND_INVALID") from exc
    if set(original) != set(HASH_FIELDS) | {"content_sha256"}:
        raise DecisionError("MORNING_SEND_FIELDS_INVALID")
    payload = original["payload"]
    observed = datetime.fromisoformat(payload["observed_at"].replace("Z", "+00:00"))
    expires = datetime.fromisoformat(payload["expires_at"].replace("Z", "+00:00"))
    if mode == "live" and expires - observed > timedelta(minutes=5):
        raise DecisionError("MORNING_SEND_TTL_INVALID")
    identity = {k: original[k] for k in ("mailbox_id", "message_id")}
    deadline = time.monotonic() + 12

    def invoke(operation: str, args: dict) -> Any:
        remaining = deadline - time.monotonic()
        if operation == SEND:
            now = _now()
            if now < observed or (mode == "live" and now.date().isoformat() != payload["day"]):
                raise DecisionError("MORNING_SEND_OUTSIDE_SOURCE_WINDOW")
            remaining = min(remaining, (expires - now).total_seconds())
        if remaining <= 0:
            raise DecisionError("MORNING_SEND_BUDGET_EXPIRED")
        return call_once(operation, copy.deepcopy(args), timeout_seconds=min(3, remaining))

    for attempt in range(2):
        try:
            result = invoke(SEND, original)
        except DecisionError as exc:
            if not _transient(exc):
                raise
        else:
            if not isinstance(result, dict) or result.get("outcome") not in ("created", "already_present"):
                raise DecisionError("MORNING_SEND_OUTCOME_UNPROVEN")
            _validate_receipt(result.get("receipt"), original)
            return result
        try:
            found = invoke(GET, identity)
        except LiangHuiMcpError as exc:
            if exc.code != "NOT_FOUND":
                raise
            if attempt:
                raise DecisionError("MORNING_SEND_NOT_FOUND_AFTER_RETRY") from exc
            time.sleep(0.25)
        else:
            return _readback(found, original)
    raise AssertionError("unreachable")
