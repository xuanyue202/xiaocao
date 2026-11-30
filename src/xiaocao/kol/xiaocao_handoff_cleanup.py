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


def _cloud_receipt_digest(receipt: dict) -> str:
    body = json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def _ready_upload(rows, media: dict) -> dict | None:
    sha = str(media.get("media_sha256") or "")
    if not re.fullmatch(r"[a-f0-9]{64}", sha):
        return None
    job_id = f"kol-netdisk-{sha[:16]}"
    path = media.get("media_path")
    latest = {r["job_id"]: r for r in rows if r.get("video_path") == path or r.get("job_id") == job_id}
    ready = latest.get(job_id) or {}
    proof = ready.get("browser_evidence") or {}
    basename = media.get("media_basename")
    if (not path or not basename or Path(path).name != basename
        or ready.get("event") != "netdisk_video_ready" or ready.get("status") != "video_ready"
        or ready.get("provider") != "baidu_consumer_page"
        or ready.get("video_path") != path or ready.get("video_sha256") != sha
        or ready.get("video_basename") != basename
        or type(media.get("media_size_bytes")) is not int or media["media_size_bytes"] <= 0
        or ready.get("video_size_bytes") != media["media_size_bytes"]
        or ready.get("source_mode") not in {"uploaded", "existing"}
        or proof.get("target_name") != basename or proof.get("visible_state") != "video_present"
        or not re.fullmatch(r"[a-f0-9]{64}", str(proof.get("snapshot_sha256") or ""))
        or any(row.get("status") != "video_ready" for row in latest.values())):
        return None
    return ready


def _bound_media(service, capture_id: str) -> tuple[dict, dict]:
    capture = service.capture_store.latest(capture_id) or {}
    media = service._event("media_validated", capture_job_id=capture_id) or {}
    path = Path(str(media.get("media_path") or ""))
    sha = str(media.get("media_sha256") or "")
    if (capture.get("status") != "downloaded" or capture.get("user_resume_required")
        or capture.get("media_path") != str(path) or not path.is_absolute()
        or not re.fullmatch(r"[a-f0-9]{64}", sha)
        or service._event("media_integrity_rejected", capture_job_id=capture_id, media_sha256=sha)):
        raise EnrichmentError("local_media_capture_binding_unverified")
    return capture, media


def uploaded_media_after_local_cleanup(service, capture_id: str) -> tuple[dict, dict] | None:
    """Reopen the exact upload/deletion proof without accepting unknown missing files."""
    rows = service.events()
    relevant = [
        r for r in rows if r.get("capture_job_id") == capture_id
        and r.get("event") in {"local_cloud_media_deleted", "local_cloud_media_deletion_claimed"}
    ]
    if not relevant:
        return None
    _capture, media = _bound_media(service, capture_id)
    if _path_exists(Path(media["media_path"])):
        return None
    ready = _ready_upload(service.netdisk.store.read(), media)
    proof = relevant[-1]
    expected = {
        "media_sha256": media["media_sha256"], "media_path": media["media_path"],
        "media_size_bytes": media["media_size_bytes"], "netdisk_job_id": (ready or {}).get("job_id"),
        "netdisk_receipt_sha256": _cloud_receipt_digest(ready) if ready else None,
    }
    if ready is None or any(proof.get(k) != v for k, v in expected.items()):
        raise EnrichmentError("local_media_deletion_receipt_unverified")
    if proof.get("event") == "local_cloud_media_deleted" and proof.get("local_path_absent") is not True:
        raise EnrichmentError("local_media_deletion_receipt_unverified")
    return media, ready


def cleanup_uploaded_media(lease_root, identity, capture_id, service, *, not_open=_not_open):
    """Require a completed Baidu upload. The caller holds the canonical source slot."""
    from xiaocao.yangsheng.capture import lifecycle_lease

    with media_acceptance_lease(lease_root, identity):
        capture, media = _bound_media(service, capture_id)
        path = Path(media["media_path"])
        ready = _ready_upload(service.netdisk.store.read(), media)
        if ready is None:
            return {"status": "retained", "reason": "local_media_cloud_receipt_unverified"}
        if not _path_exists(path):
            return {"status": "local_file_absent"}
        cleanup = service._event("capture_cleanup_completed", capture_job_id=capture_id,
                                 media_repair_revision=(capture.get("media_repair") or {}).get("revision"))
        if cleanup is None:
            raise EnrichmentError("local_media_capture_cleanup_unverified")
        validate_cleanup_evidence(cleanup)

        job_id = ready["job_id"]
        with lifecycle_lease(closing=True), service.netdisk.store.job_lock(job_id):
            if _ready_upload(service.netdisk.store.read(), media) != ready:
                raise EnrichmentError("local_media_cloud_receipt_changed")
            verified = service.validate_media(capture_id)
            if any(verified.get(k) != media[k] for k in ("media_sha256", "media_size_bytes", "media_path")):
                raise EnrichmentError("local_media_capture_acceptance_failed")
            size, sha = media["media_size_bytes"], media["media_sha256"]
            evidence = {
                "capture_job_id": capture_id, "media_sha256": sha, "media_path": str(path),
                "media_size_bytes": size, "netdisk_job_id": job_id,
                "netdisk_receipt_sha256": _cloud_receipt_digest(ready),
            }

            def claim():
                service._append("local_cloud_media_deletion_claimed", **evidence)

            _remove_exact_file(path, size, sha, claim, not_open=not_open)
            service._append("local_cloud_media_deleted", **evidence, local_path_absent=True)
            return {"status": "deleted", "capture_job_id": capture_id, "media_size_bytes": size}


def audit_local_capture_files(subscription_dir, *, shared_ledger=None, netdisk_rows=()):
    """Inspect only paths with an exact local capture receipt."""
    def rows(path):
        return [json.loads(line) for line in path.read_text().splitlines() if line] if path.is_file() else []

    manifest = subscription_dir / "manifest.json"
    items = json.loads(manifest.read_text())["items"] if manifest.is_file() else {}
    result = []

    def add(directory, capture_id, *, identity=None, handoff=False, require_present=False):
        media = next((row for row in reversed(rows(directory / "events.jsonl"))
                      if row.get("event") == "media_validated" and row.get("capture_job_id") == capture_id), None)
        if media is None:
            return
        path = Path(media["media_path"])
        present = _path_exists(path)
        if require_present and not present:
            return
        result.append({"identity": identity, "capture_job_id": capture_id, "event_dir": str(directory),
                       "basename": path.name, "handoff": handoff, "present": present,
                       "cloud_ready": present and _ready_upload(netdisk_rows, media) is not None})

    for identity, item in items.items():
        if item.get("capture_job_id"):
            add(subscription_dir / "items" / identity, item["capture_job_id"],
                identity=identity, handoff=item["status"] == "completed")

    if shared_ledger is not None:
        shared = {r["job_id"]: r for r in rows(shared_ledger)}
        known = {r["capture_job_id"] for r in result}
        pending = {capture_id for capture_id, row in shared.items() if capture_id not in known
                   and row.get("media_path") and _path_exists(Path(row["media_path"]))}
        for directory in sorted(shared_ledger.parent.glob("kol_xiaocao_live*")):
            if directory.is_dir() and not directory.is_symlink():
                for capture_id in pending:
                    add(directory, capture_id, require_present=True)
        counts = {key: sum(r["capture_job_id"] == key for r in result) for key in pending}
        for row in result:
            if counts.get(row["capture_job_id"], 1) != 1:
                row["cloud_ready"] = False
    return result
