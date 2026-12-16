"""Fault injection at the real LiangHui JSON-RPC boundary. No network."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
import requests

from tests.test_kol_household import _Response
from tests.test_morning_snapshot import _write
from xiaocao.kol.decisions import DecisionError
from xiaocao.kol.household import LiangHuiMcpClient
from xiaocao.kol import morning_delivery
from xiaocao.kol.morning_snapshot import _content_sha256


NOW = datetime.fromisoformat("2026-12-15T09:25:00+08:00")


@pytest.fixture
def waits(monkeypatch):
    delays = []
    monkeypatch.setattr(morning_delivery, "sleep", delays.append)
    return delays


@pytest.fixture
def message(tmp_path, monkeypatch, waits):
    monkeypatch.setattr(morning_delivery, "_now", lambda: NOW)
    path = _write(tmp_path, mode="live", observed=NOW,
                  expires=NOW + timedelta(seconds=300))
    return json.loads(path.read_text())["message"]


def _client(steps, calls):
    def opener(request, timeout):
        params = json.loads(request.data)["params"]
        calls.append((params["name"], params["arguments"], timeout))
        step = steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, _Response):
            return step
        if isinstance(step, str):
            return _Response({"id": 1, "jsonrpc": "2.0", "error": {
                "code": -32004 if step == "NOT_FOUND" else -32009,
                "message": "rejected", "data": {"code": step}}})
        return _Response({"id": 1, "jsonrpc": "2.0", "result": {"structuredContent": step}})
    return LiangHuiMcpClient("https://example.test/mcp", {}, opener=opener)


def _stored(message):
    return {**message, "family_id": "family", "created_by": "sender",
            "created_at": "2026-12-15T01:25:00.000Z", "status": "pending", "ack_receipt": None}


def _receipt(message):
    values = _stored(message)
    receipt = {k: values[k] for k in ("family_id", "mailbox_id", "message_id", "message_type",
                                      "schema_version", "content_sha256", "created_by", "created_at")}
    return {"outcome": "created", "receipt": dict(receipt, operation="send_mailbox_message")}


SEND = "send_mailbox_message"
GET = "get_mailbox_message"


def test_first_send_lost_before_creation_recovers_same_envelope(message, waits):
    calls = []
    client = _client([requests.Timeout(), "NOT_FOUND", _receipt(message)], calls)
    result = client.call_tool(SEND, message)
    assert result == _receipt(message)
    assert [name for name, _, _ in calls] == [SEND, GET, SEND]
    assert calls[0][1] == calls[2][1] == message
    assert calls[1][1] == {k: message[k] for k in ("mailbox_id", "message_id")}
    assert all(0 < timeout <= 3 for _, _, timeout in calls)
    assert waits == [0.25]


def test_response_lost_after_creation_does_not_send_twice(message, waits):
    calls = []
    client = _client([requests.ConnectionError(), _stored(message)], calls)
    result = client.call_tool(SEND, message)
    assert result["outcome"] == "already_present"
    assert result["receipt"] == _receipt(message)["receipt"]
    assert [c[0] for c in calls] == [SEND, GET]
    assert not waits


@pytest.mark.parametrize("step", [
    "CONFLICT", "AUTHENTICATION_REQUIRED", "UPSTREAM_ERROR", requests.Timeout(),
    {"status": "NOT_FOUND"}, {"message": None},
    _Response({"id": 2, "jsonrpc": "2.0", "error": {
        "code": -32004, "message": "absent", "data": {"code": "NOT_FOUND"}}}),
    _Response({"id": 1, "jsonrpc": "2.0", "error": {
        "code": -32009, "message": "absent", "data": {"code": "NOT_FOUND"}}}),
])
def test_unknown_readback_never_grants_retry(message, step, waits):
    calls = []
    with pytest.raises(DecisionError):
        _client([requests.Timeout(), step], calls).call_tool(SEND, message)
    assert [c[0] for c in calls] == [SEND, GET]
    assert not waits


@pytest.mark.parametrize("field", ["message_id", "mailbox_id", "content_sha256", "subject", "created_at"])
def test_invalid_readback_never_confirms_or_resends(message, field):
    calls = []
    with pytest.raises(DecisionError):
        _client([requests.Timeout(), {**_stored(message), field: "different"}], calls).call_tool(SEND, message)
    assert [c[0] for c in calls] == [SEND, GET]


@pytest.mark.parametrize("created", [True, False])
def test_retry_ambiguous_only_reconciles(message, created):
    calls = []
    steps = ["UPSTREAM_ERROR", "NOT_FOUND", requests.Timeout(),
             _stored(message) if created else "NOT_FOUND"]
    client = _client(steps, calls)
    if created:
        assert client.call_tool(SEND, message)["outcome"] == "already_present"
    else:
        with pytest.raises(DecisionError, match="NOT_FOUND_AFTER_RETRY"):
            client.call_tool(SEND, message)
    assert [c[0] for c in calls] == [SEND, GET, SEND, GET]


def test_retry_keeps_expiry(message, monkeypatch):
    calls = []
    clocks = iter([NOW, NOW + timedelta(minutes=5)])
    monkeypatch.setattr(morning_delivery, "_now", lambda: next(clocks))
    with pytest.raises(DecisionError, match="EXPIRED"):
        _client([requests.Timeout(), "NOT_FOUND"], calls).call_tool(SEND, message)
    assert [c[0] for c in calls] == [SEND, GET]


def test_live_cannot_extend_five_minute_limit(message):
    calls = []
    message["payload"]["expires_at"] = (NOW + timedelta(hours=2)).isoformat()
    message["content_sha256"] = _content_sha256(message)
    with pytest.raises(DecisionError, match="TTL_INVALID"):
        _client([], calls).call_tool(SEND, message)
    assert not calls


def test_transport_budget_checked_again_before_retry(message, monkeypatch):
    calls = []
    clocks = iter([0, 0, 1, 13])
    monkeypatch.setattr(morning_delivery, "monotonic", lambda: next(clocks))
    with pytest.raises(DecisionError, match="BUDGET_EXPIRED"):
        _client([requests.Timeout(), "NOT_FOUND"], calls).call_tool(SEND, message)
    assert [c[0] for c in calls] == [SEND, GET]


def test_cross_midnight_live_closed_but_replay_keeps_observation_day(tmp_path, message, monkeypatch):
    observed = NOW.replace(hour=23, minute=59)
    monkeypatch.setattr(morning_delivery, "_now", lambda: observed + timedelta(minutes=2))
    calls = []
    for mode in ("live", "replay"):
        path = _write(tmp_path, mode=mode, observed=observed, expires=observed + timedelta(minutes=5))
        envelope = json.loads(path.read_text())["message"]
        client = _client([requests.Timeout(), "NOT_FOUND", _receipt(envelope)], calls)
        if mode == "live":
            with pytest.raises(DecisionError, match="OUTSIDE_SOURCE_WINDOW"):
                client.call_tool(SEND, envelope)
            assert not calls
        else:
            assert client.call_tool(SEND, envelope) == _receipt(envelope)
            assert calls[0][1] == calls[-1][1] == envelope


def test_bad_hash_and_wrong_mode_are_rejected_before_first_send(message):
    calls = []
    message["payload"]["views"] = []
    with pytest.raises(DecisionError):
        _client([], calls).call_tool(SEND, message)
    message["payload"]["mode"] = "replay"
    message["content_sha256"] = _content_sha256(message)
    with pytest.raises(DecisionError):
        _client([], calls).call_tool(SEND, message)
    assert calls == []


@pytest.mark.parametrize("operation", [SEND, "ack_mailbox_message", "put_kol_record", "once"])
def test_no_implicit_retry_for_other_writes_or_single_call(message, operation):
    calls = []
    client = _client([requests.Timeout()], calls)
    with pytest.raises(DecisionError):
        if operation == "once":
            client.call_tool_once(SEND, message, timeout_seconds=1)
        else:
            if operation == SEND:
                message["mailbox_id"] = "kol.handoff"
            client.call_tool(operation, message)
    assert len(calls) == 1


def test_application_conflict_and_bad_receipt_do_not_retry(message):
    bad = _receipt(message)
    bad["receipt"]["content_sha256"] = "a" * 64
    for step in ("CONFLICT", bad):
        calls = []
        with pytest.raises(DecisionError):
            _client([step], calls).call_tool(SEND, message)
        assert len(calls) == 1


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("redirect_operation", [SEND, GET])
def test_redirect_cannot_replay_post_or_establish_absence(message, status, redirect_operation):
    calls = []

    class Redirect(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):
            operation = json.loads(request.body)["params"]["name"]
            calls.append((operation, request.url))
            if operation != redirect_operation:
                raise requests.Timeout()
            response = requests.Response()
            response.request = request
            response.url = request.url
            response.status_code = status
            response.headers["Location"] = "https://example.test/repeated"
            response._content = b"{}"
            return response

    url = "https://example.test/mcp"
    client = LiangHuiMcpClient(url, {})
    client.session.mount("https://", Redirect())
    with pytest.raises(DecisionError):
        client.call_tool(SEND, message)
    expected = [(SEND, url)] + ([(GET, url)] if redirect_operation == GET else [])
    assert calls == expected


@pytest.mark.parametrize("created", [True, False])
def test_body_interrupted_reconciles_before_retry(message, created):
    calls = []
    steps = [requests.exceptions.ChunkedEncodingError()]
    steps.extend([_stored(message)] if created else ["NOT_FOUND", _receipt(message)])
    result = _client(steps, calls).call_tool(SEND, message)
    assert result["outcome"] == ("already_present" if created else "created")
    assert [c[0] for c in calls] == ([SEND, GET] if created else [SEND, GET, SEND])
