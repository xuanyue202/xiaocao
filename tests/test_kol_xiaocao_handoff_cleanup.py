from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json

import pytest

from xiaocao.kol.enrichment_types import EnrichmentError
from xiaocao.kol.xiaocao_handoff_cleanup import cleanup_local_handoff_media, media_acceptance_lease


@pytest.fixture
def completed(tmp_path, monkeypatch):
    root = tmp_path / "subscription"
    identity = "kol-wechat-item"
    path = tmp_path / "capture-compressed.mp4"
    path.write_bytes(b"sample video")
    size = path.stat().st_size
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    netdisk_path = "/课程/自己的课/小草/" + path.name
    snapshot = {"status": "video_ready", "job_id": "disk-job", "video_sha256": sha,
                "handoff_id": "a" * 64, "video_size_bytes": size, "video_basename": path.name,
                "netdisk_path": netdisk_path}
    capsule = {"handoff_id": "a" * 64, "capture_job_id": "capture", "media_basename": path.name,
               "media_size_bytes": size, "media_sha256": sha, "netdisk_job_id": "disk-job",
               "netdisk_job_snapshot": snapshot, "cloud_reference": "baidu:" + netdisk_path}
    handoff_path = root / "items" / identity / "handoffs" / "capture.json"
    handoff_path.parent.mkdir(parents=True)
    handoff_path.write_text(json.dumps(capsule))
    item = {"status": "completed", "identity": identity, "capture_job_id": "capture",
            "mailbox_id": "kol.handoff", "mailbox_message_id": "a" * 64, "handoff_id": "a" * 64,
            "mailbox_content_sha256": "b" * 64, "handoff_path": str(handoff_path)}
    message = {"mailbox_id": "kol.handoff", "message_id": "a" * 64, "status": "pending",
               "content_sha256": "b" * 64, "payload": capsule}
    history = {
        "media_validated": {"media_size_bytes": size, "media_path": str(path)},
        "cloud_handoff_published": {"netdisk_job_id": "disk-job", "handoff_claim_idempotency_key": "a" * 64,
                                   "handoff_path": str(handoff_path),
                                   "handoff_sha256": hashlib.sha256(handoff_path.read_bytes()).hexdigest()},
        "capture_cleanup_completed": {"process_gone": True, "api_status_unavailable": True,
                                      "capture_proxy_detached": True,
                                      "listeners": {"2022": False, "2023": False},
                                      "proxy_flags": {"HTTPEnable": 0, "HTTPSEnable": 0,
                                                      "ProxyAutoConfigEnable": 0, "SOCKSEnable": 0},
                                      "observed_at": "2026-11-30T18:00:00+08:00"},
    }
    cloud = {"job_id": "disk-job", "event": "netdisk_video_ready", "status": "video_ready",
             "source_mode": "uploaded", "video_path": str(path), "video_size_bytes": size,
             "video_basename": path.name, "video_sha256": sha,
             "browser_evidence": {"target_name": path.name, "visible_state": "video_present"}}
    appended = []
    service = SimpleNamespace(
        _append=lambda event, **fields: appended.append({"event": event, **fields}),
        _event=lambda event, **binding: history.get(event),
        capture_store=SimpleNamespace(latest=lambda _: {"status": "downloaded", "media_path": str(path)}),
        netdisk=SimpleNamespace(_netdisk_path=lambda _: netdisk_path,
                                store=SimpleNamespace(read=lambda: [cloud], job_lock=lambda _: nullcontext())),
    )
    monkeypatch.setattr("xiaocao.yangsheng.capture.lifecycle_lease", lambda **_: nullcontext())
    monkeypatch.setattr("xiaocao.kol.xiaocao_capture_acceptance._inspect_identity",
                        lambda *_: {"passed": True, "capture_job_id": "capture", "media_path": str(path)})
    return root, path, item, capsule, service, message, cloud, appended


def test_pending_ack_is_enough_after_exact_get_and_capture_acceptance(completed):
    root, path, item, capsule, service, message, _, appended = completed
    def read(handoff_id, *, expected_content_sha256):
        assert handoff_id == item["handoff_id"] and expected_content_sha256 == item["mailbox_content_sha256"]
        return message
    result = cleanup_local_handoff_media(root, item, capsule, service, read, not_open=lambda _: True)
    assert result["status"] == "deleted" and not path.exists()
    assert appended[0]["event"] == "local_handoff_media_deletion_claimed"
    assert appended[0]["capture_acceptance"]["passed"]
    assert appended[1]["event"] == "local_handoff_media_deleted" and appended[1]["local_path_absent"]


@pytest.mark.parametrize(("fault", "reason"), [
    ("mailbox", "local_media_mailbox_readback_unverified"),
    ("cloud", "local_media_cloud_receipt_unverified"),
    ("acceptance", "local_media_capture_acceptance_failed"),
    ("busy", "local_media_open_or_usage_unverified"),
    ("hash", "local_media_hash_changed"),
    ("symlink", "local_media_file_identity_changed"),
])
def test_cleanup_retains_file_without_all_evidence(completed, monkeypatch, fault, reason):
    root, path, item, capsule, service, message, cloud, appended = completed
    if fault == "mailbox":
        message["payload"] = {**capsule, "media_sha256": "f" * 64}
    if fault == "cloud":
        cloud["status"] = "upload_claimed"
    if fault == "acceptance":
        monkeypatch.setattr("xiaocao.kol.xiaocao_capture_acceptance._inspect_identity",
                            lambda *_: {"passed": False})
    if fault == "hash":
        path.write_bytes(b"tamper video")
    if fault == "symlink":
        other = path.with_name("other.mp4")
        path.rename(other)
        path.symlink_to(other)
    with pytest.raises(EnrichmentError, match=reason):
        cleanup_local_handoff_media(root, item, capsule, service, lambda *a, **k: message,
                                    not_open=lambda _: fault != "busy")
    assert path.exists() and appended == []


def test_an_acceptance_read_holds_off_cleanup(completed):
    root, path, item, capsule, service, message, _, appended = completed
    with media_acceptance_lease(root, item["identity"]):
        with pytest.raises(EnrichmentError, match="local_media_acceptance_busy"):
            cleanup_local_handoff_media(root, item, capsule, service, lambda *a, **k: message)
    assert path.exists() and appended == []
