"""Download and assemble finite recording parts under the original capture."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

from .capture import canonical_xiaoetong_source, resolve_candidate, _safe_download_task
from .enrichment_types import EnrichmentDiagnosticError, EnrichmentError
from .media_integrity import finite_duration_matches
from .recorded_recovery import resource_hash, validate_recorded_proof


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _probe(path: Path, runner=subprocess.run) -> float:
    result = runner(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "json", str(path)], check=True, capture_output=True, text=True)
    return float(json.loads(result.stdout)["format"]["duration"])


def _proofs(capture: dict, item: dict) -> list[dict]:
    state = capture["recorded_parts"]
    result = []
    for entry in state["proofs"]:
        path = Path(entry["path"])
        if path.is_symlink() or not path.is_file() or _sha(path) != entry["sha256"]:
            raise EnrichmentError("recorded part proof changed")
        proof = json.loads(path.read_text())
        validate_recorded_proof(proof, item, capture["job_id"])
        for key in ("catalog_evidence", "detail_evidence", "play_evidence", "finite_playlist"):
            evidence = proof[key]
            if not Path(evidence["path"]).is_file() or _sha(Path(evidence["path"])) != evidence["sha256"]:
                raise EnrichmentError("recorded part merchant evidence changed")
        result.append(proof)
    expected = result[0]["recording_parts"]
    inventory = [
        {key: row.get(key) for key in ("title", "resource_id", "duration_seconds", "course_id")}
        for row in state["recordings"]
    ]
    if (len(result) < 2 or [proof["recording"] for proof in result] != expected
        or inventory != expected
        or any(proof.get("recording_parts") != expected for proof in result)):
        raise EnrichmentError("recorded part set is incomplete or changed")
    return result


def _part_candidate(proof: dict, service) -> dict:
    source = canonical_xiaoetong_source(
        f"https://{proof['app_id']}.h5.xiaoeknow.com/p/course/video/"
        f"{proof['recording']['resource_id']}")
    current = dict(candidate_key="id:"+proof["candidate_id"],
                   expected_source=source, expected_media_file_id=proof["media_file_id"],
                   recorded_replay_binding=proof)
    candidate = resolve_candidate(current, service.sniffer.candidates())
    if candidate is None:
        raise EnrichmentError("recorded part ticket requires exact same-file refresh")
    day = proof["published_at"][:10].replace("-", "")
    return {**candidate, "filename":f"{day} {proof['recording']['title']}.mp4"}


def _matches(task: dict, proof: dict) -> bool:
    meta = task.get("meta") or {}
    labels = meta.get("labels") or (meta.get("req") or {}).get("labels") or {}
    return (
        labels.get("capture_id") == proof["candidate_id"]
        and labels.get("recorded_resource_id") == proof["recording"]["resource_id"]
        and labels.get("recorded_media_file_id") == proof["media_file_id"]
        and labels.get("type") == "live_capture"
        and str(labels.get("compress")).lower() == "true"
    )


def _part_receipt(task: dict, proof: dict, runner) -> dict:
    safe = _safe_download_task(task)
    labels = (safe.get("meta") or {}).get("labels") or {}
    opts = (safe.get("meta") or {}).get("opts") or {}
    directory = str(opts.get("path") or "")
    name = str(safe.get("name") or opts.get("name") or "")
    if (not directory or Path(name).name != name or not name.endswith("-compressed.mp4")
        or str(labels.get("compress_inline")).lower() != "true"
        or not finite_duration_matches(labels.get("hls_duration_sec"),
                                       proof["finite_playlist"]["duration_seconds"])):
        raise EnrichmentError("recorded part task does not prove finite compressed media")
    media = Path(directory) / name
    if media.is_symlink() or not media.is_file() or media.stat().st_size <= 0:
        raise EnrichmentError("recorded part artifact is missing or unsafe")
    actual = _probe(media, runner)
    if not finite_duration_matches(actual, proof["finite_playlist"]["duration_seconds"]):
        raise EnrichmentError("recorded part artifact duration differs")
    return dict(task=safe, path=str(media.resolve()), sha256=_sha(media),
                size_bytes=media.stat().st_size, duration_seconds=actual)


def _check_other_part_claims(service, capture, proof, part, tasks):
    """Reconcile the requested part against all persisted other-job claims."""
    from .catalogue_source import latest_shared_captures, shared_capture_matches

    item_source = {
        "app_id": proof["app_id"], "resource_id": proof["recording"]["resource_id"],
        "source_event_date": proof["published_at"][:10],
        "session_hint": "preopen" if int(proof["published_at"][11:13]) < 12 else "review",
    }
    own_task = part.get("task_id")
    for task in tasks:
        meta = task.get("meta") or {}
        labels = meta.get("labels") or (meta.get("req") or {}).get("labels") or {}
        same_media = (labels.get("recorded_resource_id") == proof["recording"]["resource_id"]
                      or labels.get("recorded_media_file_id") == proof["media_file_id"]
                      or labels.get("capture_id") == proof["candidate_id"]
                      or (bool((meta.get("req") or {}).get("url"))
                          and resource_hash(meta["req"]["url"]) == proof["media_resource_sha256"]))
        if same_media and (not part.get("claimed") or str(task.get("id")) != str(own_task or "")):
            raise EnrichmentError("recorded part conflicts with another provider task")
        if (not same_media and task.get("status") in {"running", "ready", "wait"}
            and not labels.get("recorded_resource_id") and not (meta.get("req") or {}).get("url")):
            raise EnrichmentError("active provider task identity is unavailable")

    root = service.output_dir.parent.parent
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise EnrichmentError("recorded part subscription manifest is missing")
    manifest = json.loads(manifest_path.read_text())
    ledgers = [root.parent.parent / "kol_capture_jobs.jsonl"]
    for other in manifest["items"].values():
        job = other.get("capture_job_id")
        if not job or job == capture["job_id"]:
            continue
        ledger = root / "items" / other["identity"] / "capture_jobs.jsonl"
        rows = latest_shared_captures(ledger, require_existing=True)
        if not any(row["job_id"] == job for row in rows):
            raise EnrichmentError("recorded part existing capture claim is missing")
        ledgers.append(ledger)
    for ledger in ledgers:
        for row in latest_shared_captures(ledger, require_existing=True):
            if row["job_id"] == capture["job_id"]:
                continue
            if shared_capture_matches(row, item_source, file_id=proof["media_file_id"],
                                      media_hash=proof["media_resource_sha256"], match_same_session=True):
                raise EnrichmentError("recorded part conflicts with an existing session claim")
            binding = row.get("recorded_replay_binding") or {}
            other_parts = row.get("recorded_parts") or {}
            if any(part.get("resource_id") == proof["recording"]["resource_id"]
                   for part in other_parts.get("recordings", [])):
                raise EnrichmentError("recorded part conflicts with an existing part claim")
            for entry in other_parts.get("proofs", []):
                part_path = Path(str(entry.get("path") or "")).resolve()
                item_root = (root / "items").resolve()
                if (not part_path.is_relative_to(item_root) or not part_path.is_file()
                    or _sha(part_path) != entry.get("sha256")):
                    raise EnrichmentError("other recorded part proof is unavailable")
                other_proof = json.loads(part_path.read_text())
                if (other_proof.get("recording", {}).get("resource_id") == proof["recording"]["resource_id"]
                    or other_proof.get("media_file_id") == proof["media_file_id"]
                    or other_proof.get("media_resource_sha256") == proof["media_resource_sha256"]):
                    raise EnrichmentError("recorded part conflicts with an existing part claim")
            recorded = binding.get("recording") or {}
            expected = row.get("expected_source") or {}
            lineage = row.get("native_media_lineage") or binding
            if (proof["recording"]["resource_id"] in {
                    recorded.get("resource_id"), expected.get("source_resource_id")}
                or proof["media_file_id"] in {
                    row.get("expected_media_file_id"), binding.get("media_file_id")}
                or proof["media_resource_sha256"] == lineage.get("media_resource_sha256")):
                raise EnrichmentError("recorded part conflicts with an existing capture claim")


def _require_complete_recording_set(capture: dict, item: dict) -> None:
    """A numbered list does not prove that the provider published every part."""
    raise EnrichmentDiagnosticError(
        "recorded parts require independent complete-set evidence",
        category="provider_contract_error", code="recorded_parts_completeness_unverified",
        stage="recorded_catalog",
    )


def advance_recorded_parts(service, item: dict) -> dict:
    capture = service.capture_store.latest(item["capture_job_id"])
    proofs = _proofs(capture, item)
    state = json.loads(json.dumps(capture["recorded_parts"]))
    def paused():
        fresh = service.capture_store.latest(item["capture_job_id"])
        return fresh if fresh and fresh.get("user_resume_required") else None
    stopped = paused()
    if stopped:
        return stopped
    if state.get("assembly"):
        verify_assembly(capture, item, runner=service._runner)
        return capture
    if state.get("assembly_claim"):
        _require_complete_recording_set(capture, item)
        return _finish_assembly(service, capture, item, state)
    downloads = state.setdefault("downloads", [])
    while len(downloads) < len(proofs):
        downloads.append({})
    for index, proof in enumerate(proofs):
        part = downloads[index]
        if part.get("receipt"):
            receipt = part["receipt"]
            path = Path(receipt["path"])
            if (path.is_symlink() or not path.is_file()
                or path.stat().st_size != receipt["size_bytes"]
                or _sha(path) != receipt["sha256"]):
                raise EnrichmentError("recorded completed part changed")
            continue
        tasks = service.sniffer.complete_tasks_for_reconciliation()
        stopped = paused()
        if stopped:
            return stopped
        _check_other_part_claims(service, capture, proof, part, tasks)
        matches = [task for task in tasks if _matches(task, proof)]
        if len(matches) > 1:
            raise EnrichmentError("recorded part has ambiguous provider tasks")
        if part.get("task_id"):
            if len(matches) != 1 or matches[0]["id"] != part["task_id"]:
                raise EnrichmentError("recorded part provider task binding changed")
        elif matches:
            part["task_id"] = matches[0]["id"]
        elif part.get("claimed"):
            # An absent provider row cannot establish that dispatch never occurred.
            raise EnrichmentError("recorded part dispatch requires authoritative reconciliation")
        else:
            candidate = _part_candidate(proof, service)
            stopped = paused()
            if stopped:
                return stopped
            part["claimed"] = True
            capture = service.capture_store.transition(
                capture, "recorded_part_download_claimed", status="downloading",
                recorded_parts=state)
            part["task_id"] = service.sniffer.start_download(candidate)
            capture = service.capture_store.transition(
                capture, "recorded_part_download_started", status="downloading",
                download_task_id=part["task_id"], recorded_parts=state)
            return capture
        task = matches[0]
        if part.get("resume_claim") and task.get("status") in {"running", "done"}:
            stopped = paused()
            if stopped:
                return stopped
            part.pop("resume_claim")
            capture = service.capture_store.transition(
                capture, "recorded_part_resume_reconciled", recorded_parts=state)
        if task.get("status") != "done":
            if task.get("status") in {"pause", "failed", "error", "cancelled"}:
                raise EnrichmentDiagnosticError(
                    "recorded part download interrupted; reconcile original task",
                    category="transport_error", code="checkpoint_download_interrupted",
                    stage="compressed_capture")
            return service.capture_store.transition(
                capture, "recorded_part_download_progress", status="downloading",
                download_task_id=part["task_id"], download_task=_safe_download_task(task),
                recorded_parts=state)
        part["receipt"] = _part_receipt(task, proof, service._runner)
        stopped = paused()
        if stopped:
            return stopped
        capture = service.capture_store.transition(
            capture, "recorded_part_download_completed", status="downloading",
            recorded_parts=state)
    _require_complete_recording_set(capture, item)
    receipts = [part["receipt"] for part in downloads]
    folder = service.output_dir / "recorded-parts"
    folder.mkdir(exist_ok=True)
    title = proofs[0]["recording"]["title"].rsplit("片段", 1)[0]
    day = item["published_at"][:10].replace("-", "")
    target = folder / f"{day} {title}-compressed.mp4"
    temporary = folder / f".{capture['job_id']}-assembly.mp4"
    if target.exists() or target.is_symlink() or temporary.is_symlink():
        raise EnrichmentError("recorded assembly target exists without receipt")
    # Deterministic concat script names trusted, individually hash-checked files.
    concat = folder / f"{capture['job_id']}-concat.txt"
    lines = []
    for receipt in receipts:
        path = Path(receipt["path"]).resolve()
        if "'" in str(path) or "\n" in str(path):
            raise EnrichmentError("recorded part path cannot enter concat script")
        lines.append(f"file '{path}'")
    with concat.open("w") as handle:
        handle.write("\n".join(lines)+"\n")
    expected = sum(proof["finite_playlist"]["duration_seconds"] for proof in proofs)
    service._runner(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-y",
                     "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy",
                     "-movflags", "+faststart", str(temporary)], check=True,
                    capture_output=True, text=True)
    duration = _probe(temporary, service._runner)
    if not finite_duration_matches(duration, expected):
        raise EnrichmentError("recorded assembled duration differs from complete parts")
    service._runner(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i",
                     str(temporary), "-f", "null", "-"], check=True,
                    capture_output=True, text=True)
    stopped = paused()
    if stopped:
        return stopped
    assembly = dict(path=str(target), temporary_path=str(temporary), sha256=_sha(temporary),
                    size_bytes=temporary.stat().st_size, duration_seconds=duration,
                    expected_duration_seconds=expected, full_decode_passed=True,
                    parts=[dict(resource_id=proof["recording"]["resource_id"],
                                **receipt) for proof, receipt in zip(proofs, receipts)])
    # Persist the claim before the final move; interrupted recovery reconciles
    # the hash-checked temporary file rather than overwriting a target.
    state["assembly_claim"] = assembly
    capture = service.capture_store.transition(capture, "recorded_assembly_claimed",
                                               recorded_parts=state)
    return _finish_assembly(service, capture, item, state)


def _finish_assembly(service, capture, item, state):
    fresh = service.capture_store.latest(capture["job_id"])
    if fresh and fresh.get("user_resume_required"):
        return fresh
    claim = state["assembly_claim"]
    folder = (service.output_dir / "recorded-parts").resolve()
    target, temporary = Path(claim["path"]), Path(claim["temporary_path"])
    if target.parent != folder or temporary.parent != folder:
        raise EnrichmentError("recorded assembly claim path changed")
    material = target if target.exists() else temporary
    if (material.is_symlink() or not material.is_file()
        or material.stat().st_size != claim["size_bytes"]
        or _sha(material) != claim["sha256"]):
        raise EnrichmentError("recorded assembly claim artifact changed")
    state["assembly"] = claim
    if material == temporary:
        if target.exists() or target.is_symlink():
            raise EnrichmentError("recorded assembly target became occupied")
        os.replace(temporary, target)
    receipts = [part["receipt"] for part in state["downloads"]]
    completed = service.capture_store.transition(
        capture, "recorded_parts_assembled", status="downloaded",
        media_path=str(target), download_task_id=state["downloads"][0]["task_id"],
        download_task=receipts[0]["task"], recorded_parts=state)
    verify_assembly(completed, item, runner=service._runner)
    return completed


def verify_assembly(capture: dict, item: dict, *, runner=subprocess.run) -> dict:
    _require_complete_recording_set(capture, item)
    proofs = _proofs(capture, item)
    assembly = capture["recorded_parts"].get("assembly") or {}
    parts = assembly.get("parts") or []
    expected = sum(proof["finite_playlist"]["duration_seconds"] for proof in proofs)
    if (len(parts) != len(proofs) or assembly.get("full_decode_passed") is not True
        or assembly.get("expected_duration_seconds") != expected):
        raise EnrichmentError("recorded assembly completeness receipt missing")
    for part, proof in zip(parts, proofs):
        task = part.get("task") or {}
        if (part.get("resource_id") != proof["recording"]["resource_id"]
            or task.get("status") != "done" or not _matches(task, proof)
            or not finite_duration_matches(part.get("duration_seconds"),
                                           proof["finite_playlist"]["duration_seconds"])):
            raise EnrichmentError("recorded assembly part source binding changed")
    path = Path(str(assembly.get("path") or ""))
    if (str(capture.get("media_path") or "") != str(path)
        or path.is_symlink() or not path.is_file()
        or path.stat().st_size != assembly.get("size_bytes")
        or _sha(path) != assembly.get("sha256")
        or not finite_duration_matches(_probe(path, runner), expected)):
        raise EnrichmentError("recorded assembly artifact changed")
    return assembly


def handoff_parts(capture: dict) -> list[dict]:
    return [
        dict(resource_id=part["resource_id"], media_sha256=part["sha256"],
             media_size_bytes=part["size_bytes"], duration_seconds=part["duration_seconds"])
        for part in capture["recorded_parts"]["assembly"]["parts"]
    ]


def resume_recorded_part(service, capture, *, user_resume_authorized=False):
    state=json.loads(json.dumps(capture["recorded_parts"]))
    matches=[part for part in state.get("downloads",[])
             if part.get("task_id")==capture.get("download_task_id")]
    if len(matches)!=1:
        raise EnrichmentError("recorded active part resume binding ambiguous")
    part=matches[0]
    index=state["downloads"].index(part)
    proof=_proofs(capture,dict(identity=capture["source_subscription_id"],
        capture_job_id=capture["job_id"],published_at=capture["source_published_at"],
        message_sha256=capture["source_message_sha256"]))[index]
    tasks=service.sniffer.complete_tasks_for_reconciliation()
    task=next((row for row in tasks if row.get("id")==part["task_id"]),None)
    if (not task or not _matches(task,proof) or task.get("status")!="pause"
        or part.get("receipt") or part.get("resume_claim")):
        raise EnrichmentError("recorded part resume requires exact unconsumed paused task")
    if capture.get("user_resume_required") and not user_resume_authorized:
        raise EnrichmentError("recorded user pause requires explicit resume")
    fresh=service.capture_store.latest(capture['job_id'])
    if fresh and fresh != capture and fresh.get('user_resume_required'):
        return fresh
    part["resume_claim"]=True
    capture=service.capture_store.transition(fresh or capture,"recorded_part_resume_claimed",
        recorded_parts=state,user_resume_required=False)
    service.sniffer.resume_task(part["task_id"])
    current=next((row for row in service.sniffer.complete_tasks_for_reconciliation()
                  if row.get("id")==part["task_id"]),None)
    if not current or not _matches(current,proof) or current.get("status") not in {"running","done"}:
        raise EnrichmentError("recorded part resume requires authoritative readback")
    fresh=service.capture_store.latest(capture['job_id'])
    if fresh and fresh.get('user_resume_required'):
        return fresh
    part.pop("resume_claim")
    return service.capture_store.transition(fresh or capture,"recorded_part_resumed",
        recorded_parts=state,download_task=_safe_download_task(current))
