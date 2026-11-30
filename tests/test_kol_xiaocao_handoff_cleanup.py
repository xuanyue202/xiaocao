from contextlib import nullcontext
from hashlib import sha256
from types import SimpleNamespace

import pytest

from xiaocao.kol.enrichment_types import EnrichmentError
from xiaocao.kol.xiaocao_handoff_cleanup import (
    cleanup_uploaded_media,
    media_acceptance_lease,
    uploaded_media_after_local_cleanup,
)


@pytest.fixture
def uploaded(tmp_path, monkeypatch):
    root = tmp_path / "subscription"
    path = tmp_path / "capture-compressed.mp4"
    path.write_bytes(b"sample video")
    size = path.stat().st_size
    digest = sha256(path.read_bytes()).hexdigest()
    media = {"media_size_bytes": size, "media_path": str(path), "media_sha256": digest,
             "media_basename": path.name, "media_duration_seconds": 60, "capture_job_id": "capture"}
    history = {
        "media_validated": media,
        "capture_cleanup_completed": {"process_gone": True, "api_status_unavailable": True,
                                      "capture_proxy_detached": True, "listeners": {"2022": False, "2023": False},
                                      "proxy_flags": {"HTTPEnable": 0, "HTTPSEnable": 0,
                                                      "ProxyAutoConfigEnable": 0, "SOCKSEnable": 0},
                                      "observed_at": "2026-11-30T18:00:00+08:00"},
    }
    cloud = {"job_id": f"kol-netdisk-{digest[:16]}", "event": "netdisk_video_ready", "status": "video_ready",
             "source_mode": "uploaded", "provider": "baidu_consumer_page", "video_path": str(path),
             "video_size_bytes": size, "video_basename": path.name, "video_sha256": digest,
             "browser_evidence": {"target_name": path.name, "visible_state": "video_present",
                                  "snapshot_sha256": "a" * 64}}
    appended = []
    service = SimpleNamespace(
        _append=lambda event, **fields: appended.append({"event": event, **fields}),
        _event=lambda event, **binding: history.get(event), events=lambda: list(appended),
        capture_store=SimpleNamespace(latest=lambda _: {"status": "downloaded", "media_path": str(path)}),
        validate_media=lambda _: media,
        netdisk=SimpleNamespace(store=SimpleNamespace(read=lambda: [cloud], job_lock=lambda _: nullcontext())),
    )
    monkeypatch.setattr("xiaocao.yangsheng.capture.lifecycle_lease", lambda **_: nullcontext())
    return root, path, service, media, cloud, appended


def test_confirmed_upload_can_remove_local_before_mailbox_and_resume_handoff(uploaded):
    root, path, service, media, cloud, appended = uploaded
    result = cleanup_uploaded_media(root, "item", "capture", service, not_open=lambda _: True)
    assert result["status"] == "deleted" and not path.exists()
    assert appended[0]["event"] == "local_cloud_media_deletion_claimed"
    assert appended[1]["event"] == "local_cloud_media_deleted" and appended[1]["local_path_absent"]
    assert uploaded_media_after_local_cleanup(service, "capture") == (media, cloud)
    assert cleanup_uploaded_media(root, "item", "capture", service)["status"] == "local_file_absent"


@pytest.mark.parametrize(("fault", "reason"), [
    ("acceptance", "local_media_capture_acceptance_failed"),
    ("busy", "local_media_open_or_usage_unverified"),
    ("hash", "local_media_hash_changed"),
    ("symlink", "local_media_file_identity_changed"),
])
def test_cleanup_retains_file_without_all_evidence(uploaded, fault, reason):
    root, path, service, media, cloud, appended = uploaded
    if fault == "acceptance":
        service.validate_media = lambda _: {**media, "media_sha256": "changed"}
    if fault == "hash":
        path.write_bytes(b"tamper video")
    if fault == "symlink":
        other = path.with_name("other.mp4")
        path.rename(other)
        path.symlink_to(other)
    with pytest.raises(EnrichmentError, match=reason):
        cleanup_uploaded_media(root, "item", "capture", service, not_open=lambda _: fault != "busy")
    assert path.exists() and appended == []


def test_pending_upload_and_active_acceptance_keep_file(uploaded):
    root, path, service, media, cloud, appended = uploaded
    with media_acceptance_lease(root, "item"):
        with pytest.raises(EnrichmentError, match="local_media_acceptance_busy"):
            cleanup_uploaded_media(root, "item", "capture", service)
    cloud["status"] = "upload_claimed"
    assert cleanup_uploaded_media(root, "item", "capture", service)["status"] == "retained"
    assert path.exists() and appended == []


def test_missing_file_requires_exact_durable_deletion_and_current_upload_binding(uploaded):
    root, path, service, media, cloud, appended = uploaded
    assert uploaded_media_after_local_cleanup(service, "capture") is None
    cleanup_uploaded_media(root, "item", "capture", service, not_open=lambda _: True)
    appended.pop()  # The process can exit immediately after unlink.
    assert uploaded_media_after_local_cleanup(service, "capture") == (media, cloud)
    cloud["video_size_bytes"] += 1
    with pytest.raises(EnrichmentError, match="local_media_deletion_receipt_unverified"):
        uploaded_media_after_local_cleanup(service, "capture")


def test_handoff_validation_continues_with_exact_cloud_receipt_after_unlink(uploaded, monkeypatch):
    from xiaocao.kol.xiaocao_wechat import XiaocaoLiveCaptureDriver

    root, path, service, media, cloud, _ = uploaded
    cleanup_uploaded_media(root, "item", "capture", service, not_open=lambda _: True)
    service.validate_media = lambda _: pytest.fail("handoff may not require already removed bytes")
    driver = XiaocaoLiveCaptureDriver(root)
    monkeypatch.setattr(driver, "_service", lambda _: service)
    capsule = {**media, "netdisk_job_id": cloud["job_id"]}
    driver.validate_handoff_media("item", "capture", capsule)
    with pytest.raises(EnrichmentError, match="does not match its capsule"):
        driver.validate_handoff_media("item", "capture", {**capsule, "netdisk_job_id": "another"})
