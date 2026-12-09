"""Session-bound responsibility written by the actual local capture entry.

The Stop hook reads this journal and existing repair/receipt ledgers. It cannot
start a capture, change claims or accept a model-written completion flag.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Iterator
from uuid import uuid4

from ._shared import append_integrity_jsonl, canonical_sha256, read_integrity_jsonl
from .writer_progress import ConvergenceLedger, WriterProgress


AUTOMATION_ID = "xiaocao-kol-hourly-low-bandwidth-operation"
LOCAL_COMMANDS = {
    "capture-local", "capture-xiaocao-item", "capture-xiaocao-handoff",
    "capture-wechat-official", "resume-source-repair", "resume-source-wait",
    "resume-source-user-action", "reconcile-source-effect", "reconcile-source-terminal",
}
LIMIT = 1024 * 1024
SAFE_ID = re.compile(r"[A-Za-z0-9_.:+-]{1,180}")
SOURCE_WAITS = {"replay_check_not_due", "recording_not_published", "catalogue_resource_already_owned"}
CONTINUATION_PREFIX = "本会话原地采集责任尚未闭合："


class CompletionGateError(ValueError):
    pass


@contextmanager
def bounded_lock(path: Path, *, exclusive: bool = True) -> Iterator[None]:
    """A busy ledger is an evidence gap, never a hook timeout."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        end = monotonic() + 0.25
        operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        while True:
            try:
                fcntl.flock(handle, operation | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if monotonic() >= end:
                    raise CompletionGateError("completion evidence lock busy")
                sleep(0.01)
        yield


def _integrity_rows(path: Path) -> list[dict[str, Any]]:
    return read_integrity_jsonl(
        path, max_line_bytes=LIMIT, label="capture completion evidence",
        error_factory=CompletionGateError,
    )


def _identity(value: Any) -> str:
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise CompletionGateError("completion object identity invalid")
    return value


class CaptureCompletionJournal:
    def __init__(self, root: Path, session_id: str):
        self.root = root.resolve()
        self.session_id = _identity(session_id)
        self.path = self.root / "output/live/kol_completion" / f"{session_id}.jsonl"
        self.invocation_id = uuid4().hex
        self.started = False

    def append(self, event: str, **fields: Any) -> None:
        with bounded_lock(self.path.with_suffix(".lock")):
            append_integrity_jsonl(
                self.path,
                {"event": event, "automation_id": AUTOMATION_ID, "session_id": self.session_id,
                 "invocation_id": self.invocation_id,
                 "at": datetime.now(timezone.utc).isoformat(), **fields},
                max_line_bytes=LIMIT, label="capture completion",
                error_factory=CompletionGateError,
            )

    def start(self, args: Any) -> None:
        self.append(
            "command_started", command=args.command, pid=os.getpid(),
            source_identity=args.source_identity, source_adapter=args.source_adapter,
            coordinator_dir=str(args.output_dir.resolve()),
            subscription_dir=str(args.xiaocao_wechat_output_dir.resolve()),
            mailbox_dir=str(args.mailbox_output_dir.resolve()),
        )
        self.started = True

    def observe(self, value: dict[str, Any]) -> None:
        if not self.started:
            return
        progress = value.get("writer_progress")
        if isinstance(progress, dict):
            current = WriterProgress.from_dict(progress)
            safe = {key: progress[key] for key in (
                "status", "ownership", "item_identity", "stage", "next_action",
                "narrow_resume_surface", "failure_fingerprint", "deadline", "code",
                "content_terminal",
            ) if key in progress}
            if current.status == "repair_required":
                safe["adapter"] = current.failure["adapter"]
            self.append("progress_observed", progress=safe)
        if (value.get("identity") and value.get("capture_job_id")
                and value.get("terminal_status") == "completed"
                and (value.get("handoff_dispatched") or value.get("already_completed"))):
            self.append("handoff_observed", identity=_identity(value["identity"]),
                        capture_job_id=_identity(value["capture_job_id"]))
        for waiter in value.get("waiting_items") or []:
            if isinstance(waiter, dict) and waiter.get("identity") and waiter.get("capture_job_id"):
                self.append("capture_bound", identity=_identity(waiter["identity"]),
                            capture_job_id=_identity(waiter["capture_job_id"]))
        for key in ("source_results", "results"):
            for child in value.get(key) or []:
                if isinstance(child, dict):
                    self.observe(child)
        catalogue = value.get("xiaocao_catalogue")
        if isinstance(catalogue, dict):
            self.observe(catalogue)
        for key in ("source_repair_resume", "source_wait_resume",
                    "source_user_action_resume", "source_effect_reconciliation",
                    "source_terminal_reconciliation", "source_input_resume"):
            child = value.get(key)
            if isinstance(child, dict):
                self.observe(child)
        # A catalogue scan replaces only this phase; unrelated source terminal
        # results cannot close it. Missing year needs the reader's exact evidence.
        if "unresolved" in value and "held" in value:
            self.append("catalogue_observed",
                        unresolved=[{"resource_id": _identity(r["resource_id"]), "reason": r["reason"],
                                     **({"evidence_gap": r["evidence_gap"]} if r.get("evidence_gap") else {})}
                                    for r in value["unresolved"]],
                        held=[{"resource_id": _identity(r["resource_id"]), "reason": r["reason"]}
                              for r in value["held"]])

    def phase_returned(self, phase: str) -> None:
        self.append("phase_returned", phase=phase)

    def finish(self, exit_code: int, *, disposition: str = "returned") -> None:
        if self.started:
            self.append("command_returned", exit_code=exit_code, disposition=disposition)

    def rows(self) -> list[dict[str, Any]]:
        with bounded_lock(self.path.with_suffix(".lock")):
            rows = _integrity_rows(self.path)
        if any(r.get("automation_id") != AUTOMATION_ID or r.get("session_id") != self.session_id for r in rows):
            raise CompletionGateError("completion journal scope changed")
        return rows

    @staticmethod
    def _handoff_closed(start: dict[str, Any], identity: str, capture_id: str) -> bool:
        """Recheck hash-bound cloud capsule and exact mailbox GET projection."""
        directory = Path(start["subscription_dir"])
        item = json.loads((directory / "manifest.json").read_text())["items"].get(identity, {})
        if (item.get("status") != "completed" or item.get("capture_job_id") != capture_id
                or item.get("mailbox_id") != "kol.handoff"
                or item.get("mailbox_message_id") != item.get("handoff_id")
                or item.get("mailbox_readback_status") not in {"created", "already_present"}
                or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("mailbox_content_sha256") or ""))):
            return False
        capsule = json.loads(Path(item["handoff_path"]).read_text())
        unsigned = {k: v for k, v in capsule.items() if k != "handoff_sha256"}
        snapshot = capsule.get("netdisk_job_snapshot") or {}
        readbacks = _integrity_rows(Path(start["mailbox_dir"]) / "events.jsonl")
        exact_get = any(
            row.get("event") == "mailbox_exact_handoff_observed"
            and row.get("operation") == "get_mailbox_message"
            and row.get("handoff_id") == capsule.get("handoff_id")
            and row.get("content_sha256") == item.get("mailbox_content_sha256")
            and row.get("capsule_sha256") == canonical_sha256(capsule)
            and row.get("capture_job_id") == capture_id
            and row.get("source_subscription_id") == identity
            and row.get("media_sha256") == capsule.get("media_sha256")
            and row.get("observed_status") in {"pending", "acked"}
            for row in readbacks
        )
        return bool(
            exact_get
            and
            capsule.get("handoff_sha256") == canonical_sha256(unsigned)
            and capsule.get("handoff_id") == item["handoff_id"]
            and capsule.get("capture_job_id") == capture_id
            and capsule.get("source_subscription_id") == identity
            and capsule.get("netdisk_job_snapshot_sha256") == canonical_sha256(snapshot)
            and snapshot.get("status") == "video_ready"
            and snapshot.get("job_id") == capsule.get("netdisk_job_id")
            and snapshot.get("video_sha256") == capsule.get("media_sha256")
            and snapshot.get("video_size_bytes") == capsule.get("media_size_bytes")
        )

    def pending(self) -> list[dict[str, str]]:
        rows = self.rows()
        # Keep starts intact for tail events from a PTY interrupted by the host.
        # Only invocations started after interruption reactivate.
        cutoff = max((i for i, r in enumerate(rows)
                      if r["event"] == "host_interrupted"), default=-1)
        starts = {r["invocation_id"]: r for i, r in enumerate(rows)
                  if r["event"] == "command_started" and i > cutoff}
        rows = [r for r in rows if r["invocation_id"] in starts]
        returns = {r["invocation_id"]: r for r in rows if r["event"] == "command_returned"}
        pending: list[dict[str, str]] = []
        states: dict[str, dict[str, Any]] = {}
        repairs: dict[tuple[str, str], dict[str, Any]] = {}
        captures: dict[str, tuple[str, dict[str, Any]]] = {}
        catalogue: dict[str, Any] | None = None
        for row in rows:
            if row["event"] == "progress_observed":
                p = row["progress"]
                states[p["item_identity"]] = row
                if p["status"] == "repair_required":
                    repairs[(p["adapter"], p["narrow_resume_surface"])] = row
            elif row["event"] in {"handoff_observed", "capture_bound"}:
                prior = captures.get(row["identity"])
                if prior and prior[0] != row["capture_job_id"]:
                    raise CompletionGateError("original capture identity changed")
                captures[row["identity"]] = (row["capture_job_id"], starts[row["invocation_id"]])
                if row["event"] == "handoff_observed":
                    states[row["identity"]] = row
            elif row["event"] == "catalogue_observed":
                catalogue = row
        for invocation, start in starts.items():
            returned = returns.get(invocation)
            owned_rows = [r for r in rows if r["invocation_id"] == invocation]
            owned_identities = {
                r["identity"] for r in owned_rows
                if r["event"] in {"capture_bound", "handoff_observed"}
            }
            if start.get("source_identity"):
                owned_identities.add(start["source_identity"])
            phases = {r["phase"] for r in owned_rows if r["event"] == "phase_returned"}
            # A source-sweep result establishes its complete source coverage.
            # A completed catalogue phase establishes no remaining discovery.
            phases_complete = start["command"] != "capture-local" or phases >= {
                "source_sweep", "catalogue",
            }
            def recovered_targets() -> bool:
                return bool(owned_identities) and phases_complete and all(
                    identity in captures and self._handoff_closed(
                        captures[identity][1], identity, captures[identity][0])
                    for identity in owned_identities
                )
            later = [s for s in starts.values() if s["at"] > start["at"]
                     and all(s.get(k) == start.get(k) for k in
                             ("command", "source_identity", "source_adapter", "coordinator_dir", "subscription_dir", "mailbox_dir"))]
            exact_repeat = any(
                returns.get(s["invocation_id"], {}).get("exit_code") == 0
                and returns[s["invocation_id"]].get("disposition") == "returned"
                and any(r["invocation_id"] == s["invocation_id"] and (
                    r["event"] == "handoff_observed"
                    or (r["event"] == "progress_observed"
                        and r["progress"]["status"] in {"terminal", "user_action_required"})
                ) for r in rows)
                for s in later
            )
            if returned is None:
                # Preserve a live original PTY. If it died, an exact, receipted
                # recovery closes it without rerunning the acquisition hour gate.
                try:
                    os.kill(start["pid"], 0)
                    alive = True
                except ProcessLookupError:
                    alive = False
                if not alive and (exact_repeat or recovered_targets()):
                    continue
                pending.append({"identity": invocation, "stage": start["command"],
                                "reason": "original_command_not_returned"})
                continue
            observed = [r for r in rows if r["invocation_id"] == invocation
                        and r["event"] in {"progress_observed", "catalogue_observed", "handoff_observed"}]
            if returned["disposition"] != "exception" and (returned["exit_code"] == 0 or observed):
                continue
            # A successful exact repeat consumes pre-result failures. Unrelated
            # commands/selectors cannot hide them; no hour gate is repeated.
            if not (exact_repeat or recovered_targets()):
                pending.append({"identity": start.get("source_identity") or invocation,
                                "stage": start["command"], "reason": "unclassified_command_failure"})
        for (adapter, surface), row in repairs.items():
            p = row["progress"]
            start = starts[row["invocation_id"]]
            path = Path(start["coordinator_dir"]) / "convergence.jsonl"
            with bounded_lock(path.with_suffix(".jsonl.lock"), exclusive=False):
                observations, latest = ConvergenceLedger._latest_repair_lifecycle_by_target(_integrity_rows(path))
            exact = latest.get((adapter, surface))
            bound = any(target == (adapter, surface) and observed["progress"]["item_identity"] == p["item_identity"]
                        for (_digest, target), observed in observations.items())
            if not (bound and exact and exact[1]["event"] == "repair_resumed"):
                pending.append({"identity": p["item_identity"], "stage": p["stage"],
                                "reason": "agent_repair_or_exact_resume_required"})
            elif states.get(p["item_identity"], {}).get("progress", {}).get("status") == "repair_required":
                # The real narrow resume emits its following state; a lifecycle
                # record alone cannot hide unfinished media or source work.
                pending.append({"identity": p["item_identity"], "stage": p["stage"],
                                "reason": "exact_resume_outcome_required"})
        for identity, row in states.items():
            if row["event"] == "handoff_observed":
                continue  # Independently checked with the capture receipt below.
            p = row["progress"]
            if p["status"] in {"terminal", "user_action_required", "repair_required"}:
                continue
            if p["status"] == "wait_until" and p.get("code") in SOURCE_WAITS:
                continue
            pending.append({"identity": identity, "stage": p["stage"],
                            "reason": "original_continuation_or_readback_required"})
        for identity, (capture, start) in captures.items():
            p = states.get(identity, {}).get("progress", {})
            if p.get("status") == "user_action_required":
                continue
            if p.get("status") == "wait_until" and p.get("code") in SOURCE_WAITS:
                # This exception is only for an unbound capture. A claimed
                # download/upload cannot become unready and escape acceptance.
                from .xiaocao_wechat import XiaocaoLiveCaptureDriver
                if XiaocaoLiveCaptureDriver(Path(start["subscription_dir"])).can_expire_wait(
                    identity, capture, strict=True,
                ):
                    continue
            if p.get("status") == "terminal" and p.get("content_terminal") == "expired":
                # The existing narrow expiry validator already requires the
                # original source and complete idle/no-effect capture ledger.
                manifest = json.loads((Path(start["subscription_dir"]) / "manifest.json").read_text())
                item = manifest["items"].get(identity, {})
                from .xiaocao_wechat import XiaocaoLiveCaptureDriver
                if (item.get("status") == "expired" and item.get("capture_job_id") == capture
                        and XiaocaoLiveCaptureDriver(Path(start["subscription_dir"])).can_expire_wait(
                            identity, capture, strict=True)):
                    continue
            if not self._handoff_closed(start, identity, capture):
                pending.append({"identity": identity, "stage": "capture_to_handoff",
                                "reason": "original_handoff_receipt_required"})
        if catalogue:
            for item in catalogue["held"]:
                pending.append({"identity": item["resource_id"], "stage": "catalogue_reconciliation",
                                "reason": item["reason"]})
            for item in catalogue["unresolved"]:
                if item["reason"] == "live_entry":
                    continue
                evidence = item.get("evidence_gap") or {}
                if (item["reason"] == "catalogue event year is not evidenced"
                        and evidence.get("basis") == "same_resource_list_detail_lack_year"
                        and evidence.get("resource_id") == item["resource_id"]):
                    continue
                pending.append({"identity": item["resource_id"], "stage": "catalogue_evidence",
                                "reason": item["reason"]})
        return pending


def hook_result(payload: dict[str, Any], root: Path) -> dict[str, Any]:
    session = payload.get("session_id")
    if not isinstance(session, str) or not SAFE_ID.fullmatch(session):
        return {}
    journal = CaptureCompletionJournal(root, session)
    if not journal.path.exists():
        return {}
    event = payload.get("hook_event_name")
    if event == "Interrupt":
        journal.append("host_interrupted")
        return {}
    if event != "Stop":
        return {}
    try:
        pending = journal.pending()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pending = [{"identity": session, "stage": "completion_evidence",
                    "reason": "completion_evidence_unreadable_or_busy"}]
    if not pending:
        return {}
    reason = (
        CONTINUATION_PREFIX +
        json.dumps(pending[:8], ensure_ascii=False, separators=(",", ":")) +
        "。继续本次任务：核对原对象及已有副作用，诊断、范围内修复、验证并续办；"
        "不得重跑小时 gate、替换 capture/task/claim，或用总结代替回执。"
        "真实登录/验证码/协议/权限边界保持人工负责；保留具体账本证据。"
    )
    try:
        journal.append("premature_stop_blocked", pending=pending)
    except (OSError, ValueError):
        pass  # Log failure must not suppress the blocking decision.
    return {"decision": "block", "reason": reason}
