from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from xiaocao.kol._shared import canonical_sha256
from xiaocao.kol.mailbox import LiangHuiMailboxClient, MailboxError, MailboxLedger


def test_send_is_followed_by_exact_get_without_another_send(tmp_path):
    capsule = {"handoff_id": "a" * 64, "capture_job_id": "original",
               "source_subscription_id": "source", "media_sha256": "b" * 64}
    calls = []
    sent_content = {}

    def exchange(request):
        calls.append(request["operation"])
        arguments = request["arguments"]
        if request["operation"] == "send_mailbox_message":
            sent_content.update({k: v for k, v in arguments.items() if k != "content_sha256"})
            return {"operation": "send_mailbox_message", "outcome": "created", "receipt": {
                "operation": "send_mailbox_message", "family_id": "family",
                "mailbox_id": "kol.handoff", "message_id": "a" * 64,
                "message_type": "xiaocao.kol_handoff", "schema_version": 1,
                "content_sha256": arguments["content_sha256"], "created_by": "sender",
                "created_at": "2026-12-09T00:00:00.000Z",
            }}
        assert arguments == {"mailbox_id": "kol.handoff", "message_id": "a" * 64}
        return {"operation": "get_mailbox_message", "message": {
            **sent_content, "content_sha256": canonical_sha256(sent_content),
            "family_id": "family", "created_by": "sender",
            "created_at": "2026-12-09T00:00:00.000Z", "status": "pending", "ack_receipt": None,
        }}

    ledger = MailboxLedger(tmp_path)
    client = LiangHuiMailboxClient(ledger, exchange=exchange, now=lambda: datetime.now(timezone.utc))
    sent = client.publish_handoff(capsule, object_kind="video", title="原视频")
    assert client.verify_local_handoff(capsule, sent) == sent
    assert calls == ["send_mailbox_message", "get_mailbox_message"]
    readback = ledger.events()[-1]
    assert readback["event"] == "mailbox_exact_handoff_observed"
    assert readback["capsule_sha256"] == canonical_sha256(capsule)
    assert readback["media_sha256"] == "b" * 64
    # A repeated completed send performs only a GET, preserving the original claim.
    again = client.publish_handoff(capsule, object_kind="video", title="原视频")
    client.verify_local_handoff(capsule, again)
    assert calls == ["send_mailbox_message", "get_mailbox_message", "get_mailbox_message"]


@pytest.mark.parametrize("mutation", ["content", "media", "id"])
def test_exact_get_rejects_changed_bindings(tmp_path, mutation):
    capsule = {"handoff_id": "a" * 64, "media_sha256": "b" * 64}
    content = {"mailbox_id": "kol.handoff", "message_id": "a" * 64,
               "message_type": "xiaocao.kol_handoff", "schema_version": 1,
               "subject": "[视频] 原", "correlation_id": "a" * 64, "payload": capsule}
    message = {**content, "content_sha256": canonical_sha256(content), "family_id": "family",
               "created_by": "sender", "created_at": "2026-12-09T00:00:00.000Z",
               "status": "pending", "ack_receipt": None}
    if mutation == "content":
        message["subject"] = "changed"
    elif mutation == "media":
        message["payload"] = {**capsule, "media_sha256": "c" * 64}
    else:
        message["message_id"] = "d" * 64
    client = LiangHuiMailboxClient(MailboxLedger(tmp_path), exchange=lambda request: {
        "operation": "get_mailbox_message", "message": message})
    with pytest.raises(MailboxError):
        client.verify_local_handoff(capsule, {"handoff_id": "a" * 64,
                                            "content_sha256": canonical_sha256(content)})
    assert client.ledger.events() == []
