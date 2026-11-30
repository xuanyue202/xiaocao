"""Remove only the exact local video covered by a completed Xiaocao Handoff."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path

from .enrichment_types import EnrichmentError
from .xiaocao_live import validate_cleanup_evidence


@contextmanager
def media_acceptance_lease(subscription_dir: Path, identity: str):
    """Serialize acceptance and removal without holding a coordinator ledger lock."""
    if not identity or Path(identity).name != identity or identity in {".", ".."}:
        raise EnrichmentError("invalid media acceptance identity")
    lock_dir = subscription_dir / ".media-acceptance-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / f"{identity}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise EnrichmentError("local_media_acceptance_busy") from None
        yield


def _not_open(path: Path) -> bool:
    result = subprocess.run(
        ["lsof", "-t", "-nP", str(path)], capture_output=True, timeout=10,
    )
    return result.returncode == 1 and not result.stdout and not result.stderr


def _path_exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _identity(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _remove_exact_file(path: Path, size: int, sha256: str, before_delete, *, not_open) -> None:
    if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent:
        raise EnrichmentError("local_media_path_unverified")
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        before = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != size:
            raise EnrichmentError("local_media_file_identity_changed")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as media:
            if (_identity(os.fstat(media.fileno())) != _identity(before)
                or hashlib.file_digest(media, "sha256").hexdigest() != sha256
                or _identity(os.fstat(media.fileno())) != _identity(before)):
                raise EnrichmentError("local_media_hash_changed")
        if not not_open(path):
            raise EnrichmentError("local_media_open_or_usage_unverified")
        before_delete()
        if not not_open(path):
            raise EnrichmentError("local_media_open_or_usage_unverified")
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if (_identity(current) != _identity(before)
            or _identity(path.lstat()) != _identity(before)):
            raise EnrichmentError("local_media_file_identity_changed")
        os.unlink(path.name, dir_fd=parent)
        if _path_exists(path):
            raise EnrichmentError("local_media_absence_unverified")
    finally:
        os.close(parent)


def cleanup_local_handoff_media(subscription_dir, item, capsule, service, read_mailbox, *,
                                not_open=_not_open):
    """Require the caller to retain the canonical Xiaocao source slot."""
    from .xiaocao_capture_acceptance import _inspect_identity
    from xiaocao.yangsheng.capture import lifecycle_lease

    identity, capture_id = item["identity"], item["capture_job_id"]
    bundle = {"identity": identity, "capture_job_id": capture_id}
    handoff = capsule["handoff_id"]
    content = item.get("mailbox_content_sha256")
    sha, size = capsule["media_sha256"], capsule["media_size_bytes"]
    netdisk_id = capsule["netdisk_job_id"]
    if (item.get("status") != "completed" or item.get("mailbox_id") != "kol.handoff"
        or item.get("mailbox_message_id") != handoff or item.get("handoff_id") != handoff
        or capsule["capture_job_id"] != capture_id
        or not re.fullmatch(r"[a-f0-9]{64}", str(content or ""))
        or not re.fullmatch(r"[a-f0-9]{64}", str(sha))
        or type(size) is not int or size <= 0):
        raise EnrichmentError("local_media_handoff_not_completed")

    with media_acceptance_lease(subscription_dir, identity):
        fields = {"capture_job_id": capture_id, "media_sha256": sha}
        capture = service.capture_store.latest(capture_id) or {}
        media = service._event("media_validated", **fields) or {}
        cloud = service._event("cloud_handoff_published", **fields) or {}
        path = Path(str(media.get("media_path") or ""))
        if (capture.get("status") != "downloaded" or capture.get("user_resume_required")
            or capture.get("media_path") != str(path)
            or not path.is_absolute() or media.get("media_size_bytes") != size
            or path.name != capsule["media_basename"]
            or cloud.get("netdisk_job_id") != netdisk_id
            or cloud.get("handoff_claim_idempotency_key") != handoff):
            raise EnrichmentError("local_media_capture_binding_unverified")
        if not _path_exists(path):
            deleted = service._event("local_handoff_media_deleted", **fields)
            return {**bundle, "status": "already_deleted" if deleted else "local_file_absent"}

        handoff_path = Path(str(cloud.get("handoff_path") or ""))
        if (str(handoff_path) != item.get("handoff_path") or not handoff_path.is_absolute()
            or not handoff_path.resolve(strict=True).is_relative_to(
                (subscription_dir / "items" / identity / "handoffs").resolve())):
            raise EnrichmentError("local_media_cloud_capsule_unverified")
        body = handoff_path.read_bytes()
        if (hashlib.sha256(body).hexdigest() != cloud.get("handoff_sha256")
            or json.loads(body) != capsule):
            raise EnrichmentError("local_media_cloud_capsule_unverified")

        cleanup = service._event("capture_cleanup_completed", capture_job_id=capture_id,
                                 media_repair_revision=(capture.get("media_repair") or {}).get("revision"))
        if cleanup is None:
            raise EnrichmentError("local_media_capture_cleanup_unverified")
        validate_cleanup_evidence(cleanup)

        message = read_mailbox(handoff, expected_content_sha256=content)
        if (not isinstance(message, dict) or message.get("mailbox_id") != "kol.handoff"
            or message.get("message_id") != handoff or message.get("status") not in {"pending", "acked"}
            or message.get("content_sha256") != content or message.get("payload") != capsule):
            raise EnrichmentError("local_media_mailbox_readback_unverified")

        with lifecycle_lease(closing=True), service.netdisk.store.job_lock(netdisk_id):
            netdisk_rows = [r for r in service.netdisk.store.read() if r.get("video_path") == str(path)
                            or r.get("job_id") == netdisk_id]
            latest = {r["job_id"]: r for r in netdisk_rows}
            ready = latest.get(netdisk_id) or {}
            browser = ready.get("browser_evidence") or {}
            snapshot = capsule.get("netdisk_job_snapshot") or {}
            if (ready.get("event") != "netdisk_video_ready" or ready.get("status") != "video_ready"
                or ready.get("video_path") != str(path) or ready.get("video_size_bytes") != size
                or ready.get("video_sha256") != sha or ready.get("video_basename") != path.name
                or browser.get("target_name") != path.name or browser.get("visible_state") != "video_present"
                or snapshot.get("status") != "video_ready" or snapshot.get("job_id") != netdisk_id
                or snapshot.get("video_sha256") != sha or snapshot.get("video_size_bytes") != size
                or snapshot.get("handoff_id") != handoff or snapshot.get("video_basename") != path.name
                or snapshot.get("netdisk_path") != service.netdisk._netdisk_path(path.name)
                or ready.get("source_mode") not in {"existing", "uploaded"}
                or capsule.get("cloud_reference") != "baidu:" + service.netdisk._netdisk_path(path.name)
                or any(row.get("status") != "video_ready" for row in latest.values())):
                raise EnrichmentError("local_media_cloud_receipt_unverified")
            acceptance = _inspect_identity(subscription_dir, identity)
            if (not acceptance.get("passed") or acceptance.get("capture_job_id") != capture_id
                or acceptance.get("media_path") != str(path)):
                raise EnrichmentError("local_media_capture_acceptance_failed")
            evidence = {
                "capture_job_id": capture_id, "media_sha256": sha, "media_path": str(path),
                "media_size_bytes": size, "netdisk_job_id": netdisk_id, "handoff_id": handoff,
                "mailbox_content_sha256": content, "mailbox_status": message["status"],
            }

            def claim():
                service._append("local_handoff_media_deletion_claimed", **evidence,
                                capture_acceptance=acceptance)

            _remove_exact_file(path, size, sha, claim, not_open=not_open)
            service._append("local_handoff_media_deleted", **evidence, local_path_absent=True)
            return {**bundle, "status": "deleted", "media_size_bytes": size}


def audit_local_capture_files(subscription_dir, *, shared_ledger=None):
    """Inspect only paths named by capture ledgers. No directory-wide deletion."""
    def rows(path):
        return [json.loads(line) for line in path.read_text().splitlines() if line] if path.is_file() else []

    manifest = subscription_dir / "manifest.json"
    items = json.loads(manifest.read_text())["items"] if manifest.is_file() else {}
    result = []
    for identity, item in items.items():
        capture_id = item.get("capture_job_id")
        if not capture_id:
            continue
        path = subscription_dir / "items" / identity / "events.jsonl"
        events = [r for r in rows(path) if r.get("capture_job_id") == capture_id]
        media = next((r for r in reversed(events) if r.get("event") == "media_validated"), None)
        if media:
            media_path = Path(media["media_path"])
            result.append({"identity": identity, "capture_job_id": capture_id,
                           "basename": media_path.name, "handoff": item["status"] == "completed",
                           "present": _path_exists(media_path)})
    if shared_ledger is not None:
        shared = {r["job_id"]: r for r in rows(shared_ledger)}
        known = {r["capture_job_id"] for r in result}
        for capture_id, capture in shared.items():
            if capture_id in known or not capture.get("media_path"):
                continue
            media_path = Path(capture["media_path"])
            if _path_exists(media_path):
                result.append({"capture_job_id": capture_id, "basename": media_path.name,
                               "handoff": False, "present": True, "standalone": True})
    return result
