#!/usr/bin/env python3
"""Run or inspect the short-lived Ticket 07 KOL daytime operation."""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import re
import select
import shutil
import stat
import subprocess
import sys
import termios
from collections.abc import Collection
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from pathlib import Path
from time import sleep as _cloud_handoff_sleep, sleep as _household_retry_sleep
from time import monotonic
from typing import Any, Callable

from xiaocao.kol._shared import DecisionError, canonical_sha256
from xiaocao.kol.automation_slot import validate_automation_slot
from xiaocao.kol.daily import (
    AGENT_OWNED_FAILURE_CATEGORIES,
    build_classification_backfill_candidate,
    build_initial_projection_candidate,
    build_triggered_evaluation_candidate,
    DailyCoordinator,
    DailyError,
    SourceExecutionBusy,
    DailyPublicationContext,
    DailyPublicationPipeline,
    initial_projection_terminal,
    TransientSourceError,
    UserActionBlocker,
    triggered_evaluation_terminal,
    validate_source_event,
)
from xiaocao.kol.decisions import DecisionPipeline
from xiaocao.kol.claim_coverage import build_claim_extraction_request
from xiaocao.kol.enrichment_types import (
    EnrichmentDiagnosticError,
    EnrichmentError,
    NativePlaybackInputTimeout,
    validate_decision_completion,
)
from xiaocao.kol.household import LiangHuiMcpClient
from xiaocao.kol.lv_subscription import (
    BLOCKED_DOWNLOAD_PROVIDER_CONTRACT_VERSION,
    LvSubscriptionService,
)
from xiaocao.kol.mailbox import (
    LiangHuiMailboxClient,
    MailboxLedger,
    RemoteMailboxDrain,
)
from xiaocao.kol.publication import (
    PublicationLedger,
    publication_id_for_source,
    read_published_publication,
)
from xiaocao.kol.semantic_bundle import (
    SemanticBundleError,
    read_validated_bundle,
    validate_receipt_bindings,
)
from xiaocao.kol.semantic_delegation import verify_result as verify_delegated_result
from xiaocao.kol.subscription_video import (
    LV_SOURCE,
    SubscriptionVideoService,
    is_retryable_lv_transfer_timeout,
)
from xiaocao.kol.wechat_official import (
    DEFAULT_PUBLISHERS as DEFAULT_WECHAT_OFFICIAL_PUBLISHERS,
    DEFAULT_WITHIN as DEFAULT_WECHAT_OFFICIAL_WITHIN,
    OfficialAccountInbox,
    OfficialAccountOpenCliAcquirer,
    OfficialAccountSubscription,
    WechatCliOfficialAccountReader,
)
from xiaocao.kol.xiaocao_live import (
    XiaocaoLiveService,
    capture_runtime_environment,
    source_publication_time,
    validate_decision_bundle,
)
from xiaocao.kol.xiaocao_wechat import (
    DEFAULT_CONTACT as DEFAULT_XIAOCAO_WECHAT_CONTACT,
    DEFAULT_WECHAT_CLI,
    XIAOCAO_PLAYBACK_ROUTE_WECHAT_MINI_PROGRAM,
    WechatCliHistoryReader,
    XiaocaoLiveCaptureDriver,
    XiaocaoWechatLiveSubscription,
)
from xiaocao.kol.writer_progress import (
    affected_set_digest,
    FailureFingerprint,
    ProgressContractError,
    RepairValidationLedger,
    RepairValidationService,
    RolloutReadback,
    normalize_source_result,
    resolve_repository_revision,
    WriterProgress,
)
from xiaocao.live.notify import notify
from xiaocao.kol.completion_gate import (
    AUTOMATION_ID, LOCAL_COMMANDS, CaptureCompletionJournal,
)


_completion_journal: CaptureCompletionJournal | None = None


@dataclass(frozen=True)
class SourceAdapter:
    """Typed coordinator adapter; optional operations stay explicit."""

    name: str
    priority: int
    run: Any
    narrow_resume: Any
    reconcile: Any
    structured_input: Any | None = None
    discover: Any | None = None

    def coordinator_entry(self) -> dict[str, Any]:
        entry = {
            "name": self.name,
            "priority": self.priority,
            "run": self.run,
            "narrow_resume": self.narrow_resume,
            "reconcile": self.reconcile,
        }
        if self.structured_input is not None:
            entry["structured_input"] = self.structured_input
        if self.discover is not None:
            entry["discover"] = self.discover
        return entry


DEFAULT_OUTPUT = Path("output/live/kol_daily")
DEFAULT_DECISIONS = Path("output/live/kol_intelligence")
DEFAULT_LV_OUTPUT = Path("output/live/kol_lv_subscription")
DEFAULT_VIDEO_OUTPUT = Path("output/live/kol_subscription_videos")
DEFAULT_XIAOCAO_OUTPUT = Path("output/live/kol_xiaocao_live")
DEFAULT_XIAOCAO_WECHAT_OUTPUT = (
    DEFAULT_XIAOCAO_OUTPUT / "wechat_subscription"
)


def _load_household_context_with_retry(
    client: LiangHuiMcpClient,
    *,
    pause: Callable[[float], None] = _household_retry_sleep,
) -> dict[str, Any]:
    """Bound transient read-only provider failures before pausing the item."""

    for attempt in range(3):
        try:
            return client.load_context()
        except DecisionError as exc:
            if str(exc) != "亮灰 MCP request failed" or attempt == 2:
                raise
            pause((1.0, 3.0)[attempt])
    raise AssertionError("unreachable household context retry state")
DEFAULT_WECHAT_OFFICIAL_OUTPUT = Path("output/live/kol_wechat_official")
DEFAULT_MAILBOX_OUTPUT = Path("output/live/kol_mailbox")
MAX_HANDOFF_BYTES = 1024 * 1024
CLOUD_HANDOFF_POLL_SECONDS = 30
BOUNDED_SOURCE_FAILURES = frozenset({
    ("source_error", "source_temporarily_unavailable"),
})
_STRUCTURED_INPUT_STATE: ContextVar[dict[str, Any] | None] = ContextVar(
    "kol_structured_input_state",
    default=None,
)


@functools.lru_cache(maxsize=1)
def _writer_failure_revision() -> str:
    """Resolve the exact code revision bound into a repair fingerprint."""

    try:
        return resolve_repository_revision(Path(__file__).resolve().parents[1])
    except ValueError as exc:
        raise DailyError("writer failure revision cannot be resolved") from exc


def _claim_summary_from_failure_audit(audit: dict[str, Any]) -> dict[str, int]:
    claim_status = str(audit.get("claim_status") or "missing")
    if claim_status == "completed":
        return {
            "claim_count": 1,
            "receipt_count": 1,
            "uncertain_effect_count": 0,
        }
    if claim_status == "claimed":
        return {
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        }
    return {
        "claim_count": int(claim_status != "missing"),
        "receipt_count": 0,
        "uncertain_effect_count": int(claim_status in {"invalid", "unknown"}),
    }


def _requires_bounded_source_repair(failure: dict[str, Any]) -> bool:
    """Keep deterministic adapter faults from fanning out as ordinary waits."""

    return (
        str(failure.get("category") or "") in AGENT_OWNED_FAILURE_CATEGORIES
        or str(failure.get("code") or "") == "blocked_download_frame_missing"
    )


def _source_failure_repair_progress(
    *,
    adapter: str,
    item: dict[str, Any],
    affected_items: list[dict[str, Any]],
    failure: dict[str, Any],
    failure_audit: dict[str, Any] | None,
    provider_contract_version: str,
    targeted_test_profile: str,
    retryability: str = "retryable",
) -> WriterProgress:
    fingerprint = FailureFingerprint(
        adapter=adapter,
        category=str(failure["category"]),
        code=str(failure["code"]),
        stage=str(failure["stage"]),
        failure_revision=_writer_failure_revision(),
        provider_contract_version=provider_contract_version,
    )
    summary = _claim_summary_from_failure_audit(
        failure_audit or {"claim_status": "missing"}
    )
    return WriterProgress.repair_required(
        item_identity=str(item["identity"]),
        fingerprint=fingerprint,
        repair_revision=None,
        affected_set_digest=affected_set_digest([
            {
                "identity": str(row["identity"]),
                "version_key": str(row.get("version_key") or "current"),
            }
            for row in affected_items
        ]),
        claim_receipt_summary=summary,
        targeted_test_profile=targeted_test_profile,
        narrow_resume_surface=f"{adapter}:{item['identity']}",
        retryability=retryability,
    )


class SemanticInputUnavailable(DailyError):
    """The current source could not obtain its requested agent input."""

    def __init__(
        self,
        request_or_message: dict[str, Any] | str,
        field: str | None = None,
        *,
        reason: str | None = None,
    ):
        if isinstance(request_or_message, dict):
            message = reason or f"daily runner is waiting for {field} on stdin"
            self.request = request_or_message
            self.field = str(field or "")
        else:
            message = str(request_or_message)
            self.request = {}
            self.field = str(field or "")
        super().__init__(message)


def _isolated_item_failure(
    exc: EnrichmentError,
    *,
    default_stage: str,
) -> tuple[dict[str, Any], bool]:
    if isinstance(exc, EnrichmentDiagnosticError):
        failure: dict[str, Any] = {
            "category": str(exc.diagnostic_category),
            "code": str(exc.diagnostic_code),
            "stage": str(exc.diagnostic_stage),
        }
        if exc.diagnostic_exit_code is not None:
            failure["exit_code"] = exc.diagnostic_exit_code
        operation = str(
            getattr(exc, "diagnostic_operation", "") or ""
        ).strip()
        if operation:
            failure["operation"] = operation
        return (
            failure,
            exc.diagnostic_code != "provider_download_filtered",
        )
    message = str(exc)
    known = {
        "subscription browser download receipt is not evidence-bound": (
            "state_error",
            "download_receipt_not_evidence_bound",
            "download_reconciliation",
            False,
        ),
        "subscription browser download receipt is invalid": (
            "state_error",
            "download_receipt_invalid",
            "download_reconciliation",
            False,
        ),
        "subscription browser download claim is invalid": (
            "state_error",
            "download_claim_invalid",
            "download_reconciliation",
            False,
        ),
        "subscription browser command timed out": (
            "timeout",
            "opencli_timeout",
            "browser_command",
            True,
        ),
        "OpenCLI browser command timed out": (
            "timeout",
            "opencli_timeout",
            "browser_command",
            True,
        ),
        "subscription browser command failed": (
            "transport_error",
            "opencli_command_failed",
            "browser_command",
            True,
        ),
        "OpenCLI browser command failed": (
            "transport_error",
            "opencli_command_failed",
            "browser_command",
            True,
        ),
        "OpenCLI returned invalid JSON": (
            "protocol_error",
            "opencli_invalid_json",
            "browser_command",
            True,
        ),
        "OpenCLI returned a non-object result": (
            "protocol_error",
            "opencli_non_object",
            "browser_command",
            True,
        ),
        "subscription browser download outcome is uncertain": (
            "uncertain_state",
            "download_receipt_reconciliation_required",
            "download_reconciliation",
            True,
        ),
        "subscription browser download waiter did not start": (
            "local_runtime_error",
            "download_waiter_not_started",
            "download_pretrigger",
            True,
        ),
    }
    category, code, stage, retryable = known.get(
        message,
        (
            "item_error",
            "item_processing_failed",
            default_stage,
            False,
        ),
    )
    return {"category": category, "code": code, "stage": stage}, retryable


def _print(value: dict[str, Any]) -> None:
    if _completion_journal is not None:
        _completion_journal.observe(value)
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _latest_lv_video_goal(
    video_output_dir: Path,
    coordinator_events: list[dict[str, Any]],
) -> dict[str, Any]:
    manifest_path = video_output_dir / "manifest.json"
    if not manifest_path.is_file():
        return {
            "status": "not_observed",
            "success": False,
            "stage": "discovery",
        }
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "status": "invalid_state",
            "success": False,
            "stage": "manifest_validation",
        }
    items = manifest.get("items")
    if not isinstance(items, dict):
        return {
            "status": "invalid_state",
            "success": False,
            "stage": "manifest_validation",
        }
    candidates = [
        item
        for item in items.values()
        if isinstance(item, dict)
        and item.get("author") == "吕晓彤"
        and item.get("media_type") == "video"
        and item.get("present") is True
    ]
    if not candidates:
        return {
            "status": "not_observed",
            "success": False,
            "stage": "discovery",
        }
    latest = max(
        candidates,
        key=lambda item: (
            int(item.get("modified_at") or 0),
            str(item.get("version_first_seen_at") or ""),
            str(item.get("identity") or ""),
        ),
    )
    identity = str(latest.get("identity") or "")
    version = str(latest.get("version_key") or "")
    goal: dict[str, Any] = {
        "status": "pending",
        "success": False,
        "stage": "discovery",
        "identity": identity,
        "version_key": version,
        "name": str(latest.get("name") or ""),
        "modified_at": int(latest.get("modified_at") or 0),
    }
    for row in reversed(coordinator_events):
        if row.get("event") != "source_completed":
            continue
        for event in reversed((row.get("result") or {}).get("events") or []):
            if not isinstance(event, dict) or event.get("kind") != "source_event":
                continue
            binding = event.get("source_binding") or {}
            if (
                str(binding.get("source_identity") or event.get("event_id") or "")
                != identity
                or str(binding.get("publication_version") or "") != version
            ):
                continue
            report = event.get("gray_report") or {}
            if (
                report.get("status") == "published"
                and str(report.get("receipt") or "").strip()
                and str(report.get("detail_url") or "").strip()
            ):
                return {
                    **goal,
                    "status": "succeeded",
                    "success": True,
                    "stage": "report_published",
                    "analysis_status": "completed",
                    "report_status": "published",
                    "report_receipt": str(report["receipt"]),
                    "report_url": str(report["detail_url"]),
                    "coordinator_slot": str(row.get("slot") or ""),
                }
            return {
                **goal,
                "status": "incomplete",
                "stage": "report_publication",
                "analysis_status": "completed",
                "report_status": str(report.get("status") or "missing"),
            }
    decision_result_value = str(
        latest.get("decision_result_path") or ""
    ).strip()
    if decision_result_value:
        decision_result_path = Path(decision_result_value).expanduser()
        try:
            decision_result_bytes = decision_result_path.read_bytes()
            expected_result_sha256 = str(
                latest.get("decision_result_sha256") or ""
            )
            if (
                not expected_result_sha256
                or hashlib.sha256(decision_result_bytes).hexdigest()
                != expected_result_sha256
            ):
                raise ValueError("decision result hash mismatch")
            decision_result = json.loads(
                decision_result_bytes.decode("utf-8")
            )
            terminal = decision_result["items"][0]["daily_terminal"]
            binding = terminal["source_binding"]
            report = terminal["gray_report"]
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
        ):
            return {
                **goal,
                "status": "invalid_state",
                "stage": "decision_result_validation",
            }
        if (
            terminal.get("kind") == "source_event"
            and str(binding.get("source_identity") or "") == identity
            and str(binding.get("publication_version") or "") == version
            and report.get("status") == "published"
            and str(report.get("receipt") or "").strip()
            and str(report.get("detail_url") or "").strip()
        ):
            return {
                **goal,
                "status": "succeeded",
                "success": True,
                "stage": "report_published",
                "analysis_status": "completed",
                "report_status": "published",
                "report_receipt": str(report["receipt"]),
                "report_url": str(report["detail_url"]),
                "coordinator_slot": "recovered_from_decision_result",
            }
        return {
            **goal,
            "status": "incomplete",
            "stage": "report_publication",
            "analysis_status": "completed",
            "report_status": str(report.get("status") or "missing"),
        }
    if str(latest.get("enrichment_job_id") or "").strip():
        return {
            **goal,
            "status": "processing",
            "stage": "cloud_enrichment",
        }
    receipt_path = (
        video_output_dir / "receipts" / f"lv_transfer_{version}.json"
    )
    if receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {
                **goal,
                "status": "invalid_state",
                "stage": "cloud_transfer_receipt_validation",
            }
        if (
            receipt.get("status") == "completed"
            and str(receipt.get("source_identity") or "") == identity
            and str(receipt.get("source_version_key") or "") == version
        ):
            return {
                **goal,
                "status": "processing",
                "stage": "cloud_enrichment_registration",
                "transfer_status": "completed",
                "target_path": str(receipt.get("target_path") or ""),
                "target_size": int(receipt.get("target_size") or 0),
            }
        return {
            **goal,
            "status": "invalid_state",
            "stage": "cloud_transfer_receipt_validation",
        }
    claim_path = video_output_dir / "claims" / f"lv_transfer_{version}.json"
    if claim_path.is_file():
        try:
            claim = json.loads(claim_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {
                **goal,
                "status": "invalid_state",
                "stage": "cloud_transfer_claim_validation",
            }
        claim_status = str(claim.get("status") or "")
        if str(claim.get("source_identity") or "") != identity:
            return {
                **goal,
                "status": "invalid_state",
                "stage": "cloud_transfer_claim_validation",
            }
        if str(claim.get("source_version_key") or "") != version:
            return {
                **goal,
                "status": "invalid_state",
                "stage": "cloud_transfer_claim_validation",
            }
        if claim_status == "blocked":
            return {
                **goal,
                "status": "blocked",
                "stage": str(
                    claim.get("stage") or "cloud_transfer_confirmation"
                ),
                "transfer_status": claim_status,
                "trigger_attempt": int(claim.get("trigger_attempt") or 1),
                "user_action_required": True,
                "blocker_key": str(claim.get("blocker_key") or ""),
                "failure_reason": str(claim.get("failure_reason") or ""),
                "reconciliation_status": str(
                    claim.get("reconciliation_status") or ""
                ),
                **(
                    {"blocked_at": str(claim["blocked_at"])}
                    if claim.get("blocked_at")
                    else {}
                ),
            }
        return {
            **goal,
            "status": "processing",
            "stage": "cloud_transfer_confirmation",
            "transfer_status": claim_status,
            "trigger_attempt": int(claim.get("trigger_attempt") or 1),
            **(
                {"triggered_at": str(claim["triggered_at"])}
                if claim.get("triggered_at")
                else {}
            ),
            **(
                {
                    "next_poll_not_before": str(
                        claim["next_poll_not_before"]
                    )
                }
                if claim.get("next_poll_not_before")
                else {}
            ),
            **(
                {
                    "reconciliation_status": str(
                        claim["reconciliation_status"]
                    )
                }
                if claim.get("reconciliation_status")
                else {}
            ),
        }
    return {
        **goal,
        "status": "pending",
        "stage": "source_acquisition",
    }


def _read_native_agent_line(
    descriptor: int, *, timeout: float = 20 * 60, deadline: float | None = None,
) -> str:
    """Bound the entire native reply, including an abandoned partial line."""
    if deadline is None:
        deadline = monotonic() + timeout
    chunks: list[bytes] = []
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0 or not select.select([descriptor], [], [], remaining)[0]:
            raise NativePlaybackInputTimeout()
        chunk = os.read(descriptor, 4096)
        if not chunk:
            return b"".join(chunks).decode("utf-8")
        chunks.append(chunk)
        if b"\n" in chunk:
            return b"".join(chunks).split(b"\n", 1)[0].decode("utf-8") + "\n"


def _read_agent_line(request: dict[str, Any]) -> str:
    """Read one complete agent response, including long JSON over a PTY."""

    descriptor: int | None = None
    original_attributes: list[Any] | None = None
    if sys.stdin.isatty():
        descriptor = sys.stdin.fileno()
        original_attributes = termios.tcgetattr(descriptor)
        response_attributes = list(original_attributes)
        response_attributes[6] = list(original_attributes[6])
        response_attributes[3] &= ~(termios.ICANON | termios.ECHO)
        response_attributes[6][termios.VMIN] = 1
        response_attributes[6][termios.VTIME] = 0
        termios.tcsetattr(descriptor, termios.TCSANOW, response_attributes)
    try:
        timeout = {
            "initialize_liuguan_native_replay": 180,
            "activate_xiaoetong_mini_program": 20 * 60,
            "resolve_xiaoetong_page": 20 * 60,
            "observe_authorized_recorded_course": 20 * 60,
            "inspect_recorded_course_session": 5 * 60,
        }.get(request.get("action"))
        emitted = dict(request)
        deadline = None
        if timeout is not None:
            deadline = monotonic() + timeout
            emitted.update(
                input_timeout_seconds=timeout,
                input_deadline_at=(datetime.now(timezone.utc) + timedelta(seconds=timeout)).isoformat(),
            )
        print(json.dumps(emitted, ensure_ascii=False, sort_keys=True), flush=True)
        if deadline is not None:
            return _read_native_agent_line(sys.stdin.fileno(), deadline=deadline)
        return sys.stdin.readline()
    finally:
        if descriptor is not None and original_attributes is not None:
            termios.tcsetattr(
                descriptor,
                termios.TCSANOW,
                original_attributes,
            )


def _record_structured_input_consumption(
    request: dict[str, Any],
    *,
    field: str,
    path: Path,
) -> None:
    """Record one bound response, including a durable bundle reuse path."""

    structured_state = _STRUCTURED_INPUT_STATE.get()
    if structured_state is None:
        return
    progress = structured_state["progress"]
    details = progress.details
    request_values = {
        str(value)
        for value in request.values()
        if isinstance(value, (str, int)) and not isinstance(value, bool)
    }
    bindings = details["immutable_bindings"]
    if (
        structured_state.get("receipt") is not None
        or request.get("event") != details["request_kind"]
        or field != details["response_field"]
        or any(str(value) not in request_values for value in bindings.values())
    ):
        raise DailyError(
            "structured input does not match its persisted request binding"
        )
    structured_state["receipt"] = {
        "event": "structured_input_consumed",
        "request_id": details["request_id"],
        "request_schema_version": details["request_schema_version"],
        "response_field": details["response_field"],
        "immutable_bindings_sha256": hashlib.sha256(
            _canonical(bindings).encode("utf-8")
        ).hexdigest(),
        "request_sha256": hashlib.sha256(
            _canonical(request).encode("utf-8")
        ).hexdigest(),
        "response_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _read_agent_path(request: dict[str, Any], field: str) -> Path:
    audit_reply = (
        request.get("event") == "daily_xiaocao_audit_input_required"
        and field == "audit_path"
    )
    attempts = 3 if audit_reply else 1
    for attempt in range(attempts):
        prompt = request
        if (
            field == "bundle_path"
            and (request.get("adapter") == "xiaocao_live" or request.get("author") == "小草")
            and request.get("analysis_request_path")
        ):
            request_path = Path(str(request["analysis_request_path"])).expanduser().resolve()
            request_sha = hashlib.sha256(request_path.read_bytes()).hexdigest()
            packet_root = request_path.parent / ".semantic_delegation" / request_sha
            packets = [packet_root / "context_packet.json"]
            packets.extend(sorted(packet_root.glob("context-*/context_packet.json")))
            prompt = {**request, "parent_source_review_contract": {
                "packet_review_paths": [str(p.with_name("parent_source_review.json"))
                                        for p in packets if p.is_file()],
                "request_review_path": str(request_path.with_name("parent_source_review.json")),
                "packet_review_takes_precedence": True,
                "required_status": "parent_accepted",
                "schema": "xiaocao.kol.semantic_delegation.verify_semantic_review",
            }}
        if audit_reply:
            prompt = {**request, "response_field": field}
            if attempt:
                prompt["input_error"] = "expected_existing_audit_path"
        response = _read_agent_line(prompt)
        if not response:
            if request.get("analysis_request_path") or request.get("image_request_path"):
                raise SemanticInputUnavailable(request, field)
            raise SemanticInputUnavailable(
                f"daily runner requires {field} on stdin"
            )
        raw = response.strip()
        if raw.startswith("{"):
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                continue
            raw = str(value.get(field) or "").strip()
        if not raw:
            continue
        try:
            path = Path(raw).expanduser().resolve()
            if not path.is_file():
                continue
        except (OSError, ValueError):
            continue
        except RuntimeError:
            if audit_reply:
                continue
            raise
        _record_structured_input_consumption(request, field=field, path=path)
        return path
    raise SemanticInputUnavailable(request, field)


def _persisted_validated_bundle(request: dict[str, Any]) -> Path | None:
    """Reuse a request-bound bundle after an interactive runner interruption.

    This keeps an exact narrow resume independent of the original stdin while
    leaving canonical receipt and parent-review validation to the caller.
    """

    artifact_dir = str(request.get("artifact_dir") or "").strip()
    if not artifact_dir:
        return None
    candidate = (
        Path(artifact_dir).expanduser().resolve()
        / "validated_bundle.json"
    )
    return candidate if candidate.is_file() else None


def _lv_pdf_dependency_progress(
    request: dict[str, Any], bundle_path: Path, video_output_dir: Path,
    complete_transcripts: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Join a cached semantic dependency to the exact current video receipt.

    The semantic bundle describes content, not a forever-current queue state.
    Never advance publication here or replace a semantic relationship decision.
    """
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    items = bundle.get("items") or []
    relation = items[0].get("episode_relationship") if items else None
    if not isinstance(relation, dict) or relation.get("primary_source_status") != "pending":
        return None
    related = relation.get("related_source_part") or {}
    candidates = (request.get("episode_relationship_contract") or {}).get("candidates") or []
    matches = [row for row in candidates if all(
        row.get(key) == related.get(key) for key in ("identity", "version_key")
    )]
    if len(matches) != 1:
        raise DailyError("PDF primary source candidate binding is unresolved")
    candidate = matches[0]
    manifest = json.loads((video_output_dir / "manifest.json").read_text(encoding="utf-8"))
    matches = [row for row in (manifest.get("items") or {}).values()
               if row.get("provider_identity_sha256") == candidate["identity"]
               and all(row.get(key) == candidate.get(key)
                       for key in ("path", "name", "size", "modified_at"))]
    if len(matches) != 1:
        raise DailyError("PDF primary source runtime binding is unresolved")
    item = matches[0]
    base = {"primary_source_identity": item["identity"],
            "primary_source_version_key": item["version_key"],
            "related_source_part": candidate}
    for transcript in complete_transcripts:
        if (transcript.get("identity") == item["identity"]
                and transcript.get("version_key") == item["version_key"]):
            return {**base, "requires_relationship_review": True,
                    "primary_source_status": "complete", "transcript": transcript}
    claim_path = video_output_dir / "claims" / f"lv_transfer_{item['version_key']}.json"
    claim_bytes = claim_path.read_bytes()
    claim = json.loads(claim_bytes)
    if (claim.get("source_identity") != item["identity"]
            or claim.get("source_version_key") != item["version_key"]):
        raise DailyError("PDF primary source claim binding is invalid")
    base.update({"claim_path": str(claim_path.resolve()),
                 "claim_sha256": hashlib.sha256(claim_bytes).hexdigest()})
    if (claim.get("status") == "blocked" and claim.get("reconciliation_status")
            == "exact_private_copy_absent_after_bounded_retry"):
        return {**base, "requires_relationship_review": True,
                "primary_source_status": "unavailable",
                "primary_source_failure": {"receipt_reconciled": True,
                    "code": claim["reconciliation_status"],
                    "stage": claim.get("stage") or "cloud_transfer_confirmation"}}
    deadline = claim.get("next_poll_not_before")
    if claim.get("status") != "waiting_cloud_transfer_receipt" or not deadline:
        raise DailyError("PDF primary source requires exact reconciliation, not a renewed wait")
    return {**base, "requires_relationship_review": False,
            "primary_source_status": "pending", "stage": claim["stage"],
            "next_poll_not_before": deadline}


def _transcript_audit_contract(state: dict[str, Any]) -> dict[str, Any]:
    """Describe the exact character thirds consumed by transcript audit."""

    transcript_path = state.get("transcript_path")
    if transcript_path:
        # The provider count excludes the newline added by persistence. Audit
        # verification reads the persisted file without normalization.
        transcript_bytes = Path(transcript_path).read_bytes()
        if hashlib.sha256(transcript_bytes).hexdigest() != state.get("transcript_sha256"):
            raise DailyError("transcript audit evidence hash mismatch")
        character_count = len(transcript_bytes.decode("utf-8"))
    else:
        character_count = int(state.get("transcript_character_count") or 0)
    if character_count < 3:
        raise DailyError("transcript audit requires a nontrivial character count")
    first_boundary = (character_count + 2) // 3
    second_boundary = (character_count * 2 + 2) // 3
    return {
        "character_count": character_count,
        "excerpt_rule": "exact_contiguous_substring",
        "normalization": "none",
        "audit_template": {
            "video_sha256": state.get("video_sha256"),
            "transcript_sha256": state.get("transcript_sha256"),
            "checks": [
                {"position": position, "excerpt": "", "passed": False}
                for position in ("opening", "middle", "ending")
            ],
        },
        "ranges": [
            {
                "position": "opening",
                "start_char_inclusive": 0,
                "end_char_exclusive": first_boundary,
            },
            {
                "position": "middle",
                "start_char_inclusive": first_boundary,
                "end_char_exclusive": second_boundary,
            },
            {
                "position": "ending",
                "start_char_inclusive": second_boundary,
                "end_char_exclusive": character_count,
            },
        ],
    }


def _require_canonical_semantic_artifact(
    bundle_path: Path,
    request: dict[str, Any],
) -> Path:
    """Require a canonical receipt and a packet-bound semantic delegation."""

    binding_request = request
    request_path_value = request.get("analysis_request_path") or request.get(
        "request_path"
    )
    if request_path_value:
        request_path = Path(str(request_path_value)).expanduser().resolve()
        try:
            persisted = json.loads(request_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DailyError("canonical semantic request is invalid") from exc
        if not isinstance(persisted, dict):
            raise DailyError("canonical semantic request is invalid")
        binding_request = persisted
    receipt, _bundle = read_validated_bundle(bundle_path)
    validate_receipt_bindings(
        receipt,
        {
            "message_sha256": binding_request.get("message_sha256"),
            "content_sha256": binding_request.get("content_sha256"),
            "handoff_id": binding_request.get("handoff_id"),
            "media_identity": binding_request.get("media_identity"),
            "media_sha256": binding_request.get("media_sha256"),
            "transcript_sha256": (
                binding_request.get("evidence_sha256")
                or binding_request.get("transcript_sha256")
            ),
            "source_identity": (
                binding_request.get("source_identity")
                or binding_request.get("identity")
            ),
            "source_version_key": (
                binding_request.get("source_version_key")
                or binding_request.get("version_key")
            ),
        },
    )
    # Every new source consumer needs delegated analysis and parent acceptance.
    # Legacy read-only reconciliation continues through read_validated_bundle.
    try:
        if not request_path_value:
            raise ValueError("persisted analysis request path is required")
        request_sha = hashlib.sha256(request_path.read_bytes()).hexdigest()
        packet_root = request_path.parent / ".semantic_delegation" / request_sha
        draft_sha = str(receipt.bindings.get("semantic_draft_sha256") or "")
        packet_candidates = [packet_root / "context_packet.json"]
        packet_candidates.extend(sorted(packet_root.glob("context-*/context_packet.json")))
        matching_packets: list[Path] = []
        for candidate in packet_candidates:
            if not candidate.is_file():
                continue
            candidate_packet = json.loads(candidate.read_text(encoding="utf-8"))
            candidate_draft = Path(
                candidate_packet["expected_outputs"]["semantic_draft.json"]
            ).expanduser().resolve()
            if (
                candidate_draft.is_file()
                and canonical_sha256(
                    json.loads(candidate_draft.read_text(encoding="utf-8"))
                ) == draft_sha
            ):
                matching_packets.append(candidate)
        if len(matching_packets) != 1:
            raise ValueError("semantic bundle must bind exactly one delegated context packet")
        packet_path = matching_packets[0]
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        dispatch = json.loads(
            packet_path.with_name("dispatch.json").read_text(encoding="utf-8")
        )
        review_path = _semantic_parent_review_path(packet_path, request_path)
        acceptance = verify_delegated_result(
            request_path,
            packet_path=packet_path,
            agent_id=dispatch["agent_id"],
            semantic_draft=packet["expected_outputs"]["semantic_draft.json"],
            bundle_path=bundle_path,
            semantic_review=review_path,
        )
        if acceptance["semantic_acceptance"]["status"] != "parent_accepted":
            raise ValueError("parent full-source quality review requires changes")
    except (OSError, ValueError, TypeError, KeyError, SemanticBundleError, DailyError) as exc:
        raise SemanticInputUnavailable(
            request,
            "bundle_path",
            reason=f"semantic delegation acceptance failed: {exc}",
        ) from exc
    return bundle_path


def _semantic_parent_review_path(packet_path: Path, request_path: Path) -> Path:
    """Prefer the exact packet review; never fall back after its rejection."""
    packet_review = packet_path.with_name("parent_source_review.json")
    if packet_review.is_file():
        return packet_review
    request_review = request_path.with_name("parent_source_review.json")
    if not request_review.is_file():
        raise DailyError(
            "semantic delegation acceptance failed: parent full-source review is missing: "
            f"expected {packet_review} or {request_review}"
        )
    return request_review


def _persist_semantic_request(
    request: dict[str, Any],
    *,
    output_dir: Path,
    request_id: str,
) -> dict[str, Any]:
    artifact_dir = (output_dir / "semantic_requests" / request_id).resolve()
    request_path = artifact_dir / "analysis_request.json"
    value = {
        **request,
        "artifact_dir": str(artifact_dir),
        "analysis_request_path": str(request_path),
    }
    artifact_dir.mkdir(parents=True, exist_ok=True)
    if request_path.is_file():
        try:
            prior = json.loads(request_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DailyError("persisted semantic request is invalid") from exc
        if prior != value:
            raise DailyError("persisted semantic request changed after claim")
        return value
    temporary = request_path.with_name(f".{request_path.name}.partial")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(request_path)
    return value


def _verify_rollout_evidence(
    readback: RolloutReadback,
    evidence: dict[str, Any],
    *,
    args: argparse.Namespace,
) -> None:
    """Verify local rollout facts and one self-hashed Automation readback."""

    required = {
        "schema_version",
        "automation_id",
        "writer_task_id",
        "active_writer_task_ids",
        "duplicate_automation_ids",
        "automation_owner",
        "cwd",
        "target_revision",
        "observed_at",
        "enabled",
        "schedule",
        "prompt_sha256",
        "receipt_sha256",
    }
    if not isinstance(evidence, dict) or set(evidence) != required:
        raise DailyError("rollout Automation readback evidence is incomplete")
    unsigned = {key: evidence[key] for key in required - {"receipt_sha256"}}
    receipt_sha = hashlib.sha256(
        _canonical(unsigned).encode("utf-8")
    ).hexdigest()
    if evidence["receipt_sha256"] != receipt_sha:
        raise DailyError("rollout Automation readback receipt hash changed")
    observed_at = str(evidence["observed_at"])
    try:
        if datetime.fromisoformat(observed_at.replace("Z", "+00:00")).tzinfo is None:
            raise ValueError
    except ValueError as exc:
        raise DailyError("rollout Automation readback time is invalid") from exc
    active_ids = evidence["active_writer_task_ids"]
    duplicate_ids = evidence["duplicate_automation_ids"]
    repository_root = Path(__file__).resolve().parents[1]
    if (
        evidence["schema_version"] != 1
        or evidence["automation_id"] != readback.automation_id
        or evidence["writer_task_id"] != readback.writer_task_id
        or active_ids != [readback.writer_task_id]
        or duplicate_ids != []
        or evidence["automation_owner"] != readback.automation_id
        or Path(str(evidence["cwd"])).resolve() != repository_root
        or evidence["target_revision"] != readback.target_revision
        or evidence["enabled"] is not True
        or not str(evidence["schedule"] or "").startswith("RRULE:")
        or not re.fullmatch(r"[0-9a-f]{64}", str(evidence["prompt_sha256"] or ""))
    ):
        raise DailyError("rollout Automation readback does not prove one writer")

    head = resolve_repository_revision(repository_root)
    remote = subprocess.run(
        ("git", "rev-parse", "--verify", "origin/main^{commit}"),
        cwd=repository_root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        timeout=15,
    )
    remote_revision = remote.stdout.strip()
    if remote.returncode != 0 or head != readback.target_revision or remote_revision != head:
        raise DailyError("rollout target revision is not current pushed main")
    status_result = subprocess.run(
        ("git", "status", "--porcelain", "--untracked-files=all"),
        cwd=repository_root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        timeout=15,
    )
    if status_result.returncode != 0:
        raise DailyError("rollout worktree readback failed")
    unsafe_wip = [
        line
        for line in status_result.stdout.splitlines()
        if line and not line[3:].startswith(".scratch/")
    ]
    if unsafe_wip:
        raise DailyError("rollout worktree contains unprotected source WIP")
    config_path = Path(args.config).expanduser().resolve()
    if (
        not config_path.is_file()
        or stat.S_IMODE(config_path.stat().st_mode) & 0o077
    ):
        raise DailyError("rollout private config is missing or not private")
    if not Path(sys.executable).is_file():
        raise DailyError("rollout dependency runtime is unavailable")
    events_path = Path(args.output_dir).expanduser().resolve() / "events.jsonl"
    if not events_path.is_file():
        raise DailyError("rollout restored writer state is unavailable")


def _semantic_waiting_item(
    request: dict[str, Any],
    *,
    identity: str,
    version_key: str,
    name: str,
    author: str,
) -> dict[str, Any]:
    request_path = Path(
        str(request.get("analysis_request_path") or "")
    ).expanduser().resolve()
    if not request_path.is_file():
        raise DailyError("persisted semantic request is missing")
    try:
        persisted = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DailyError("persisted semantic request is invalid") from exc
    if not isinstance(persisted, dict):
        raise DailyError("persisted semantic request is invalid")
    evidence_path = Path(
        str(persisted.get("evidence_path") or request.get("evidence_path") or "")
    ).expanduser().resolve()
    evidence_sha256 = str(
        persisted.get("evidence_sha256") or request.get("evidence_sha256") or ""
    )
    if (
        not evidence_path.is_file()
        or not re.fullmatch(r"[0-9a-f]{64}", evidence_sha256)
        or hashlib.sha256(evidence_path.read_bytes()).hexdigest()
        != evidence_sha256
    ):
        raise DailyError("persisted semantic request changed evidence")
    return {
        "identity": identity,
        "version_key": version_key,
        "name": name,
        "author": author,
        "status": "waiting_semantic_input",
        "stage": "waiting_semantic_input",
        "analysis_request_path": str(request_path),
        "evidence_path": str(evidence_path),
        "evidence_sha256": evidence_sha256,
        "semantic_request_preserved": True,
        "external_business_effects_replayed": False,
    }


def _persisted_video_analysis_request(
    output_dir: Path,
    item: dict[str, Any],
) -> dict[str, Any] | None:
    request_path = (
        output_dir
        / "artifacts"
        / str(item.get("version_key") or "")
        / "analysis_request.json"
    ).resolve()
    if not request_path.is_file():
        return None
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DailyError("persisted video semantic request is invalid") from exc
    if not isinstance(request, dict):
        raise DailyError("persisted video semantic request is invalid")
    evidence_path = Path(str(request.get("evidence_path") or "")).expanduser()
    if not evidence_path.is_absolute():
        evidence_path = evidence_path.resolve()
    evidence_sha256 = str(request.get("evidence_sha256") or "")
    if (
        request.get("event") != "subscription_video_analysis_input_required"
        or request.get("source_identity") != item.get("identity")
        or request.get("source_version_key") != item.get("version_key")
        or request.get("source") != item.get("source")
        or request.get("author") != item.get("author")
        or not evidence_path.is_file()
        or not re.fullmatch(r"[0-9a-f]{64}", evidence_sha256)
        or hashlib.sha256(evidence_path.read_bytes()).hexdigest()
        != evidence_sha256
    ):
        raise DailyError("persisted video semantic request changed evidence")
    return {
        **request,
        "analysis_request_path": str(request_path),
    }


def _run_liuguan_local_companion() -> dict[str, Any]:
    # A separate non-investment catalogue; no source_event/report/handoff effects.
    from xiaocao.yangsheng.native import CaptureError
    from xiaocao.yangsheng.runtime import ENABLED, run_local, native_intervention_held
    if not ENABLED.is_file(): return {"status": "disabled"}
    try:
        value = run_local()
        if value.get("code") == "liuguan_native_connection_required":
            try:
                held = native_intervention_held()
            except CaptureError as error:
                return {**value, "status": "degraded", "code": str(error), "native_input_requested": False}
            if held:
                return {**value, "code": "liuguan_connection_unavailable_native_entry_held",
                        "native_input_requested": False}
            reply = _read_agent_json({"event": "daily_yangsheng_native_input_required",
                "action": "initialize_liuguan_native_replay", "api": "http://127.0.0.1:2022",
                "reference": "liuguan-local-discovery.md", "scope": "liuguan_only"})
            # The reply is only a wakeup; actual native socket/identity is re-read.
            if reply.get("operation") == "initialize_liuguan_native_replay" and reply.get("status") == "connected":
                value = run_local()
            else: value = {"status": "waiting", "code": "liuguan_native_connection_required"}
        return value
    except NativePlaybackInputTimeout:
        return {"status": "waiting", "code": "liuguan_native_input_timeout"}
    except CaptureError as error: return {"status": "degraded", "code": str(error)}
    except Exception:
        return {"status": "degraded", "code": "liuguan_local_companion_failed"}


def _finish_liuguan_local_companion(result: dict[str, Any]) -> dict[str, Any]:
    from xiaocao.yangsheng.native import CaptureError
    from xiaocao.yangsheng.runtime import finish
    try: return finish(preserve_backend=result.get("health") in {"waiting", "degraded"})
    except (CaptureError, OSError, ValueError) as error:
        return {"status": "waiting", "code": str(error) if isinstance(error, CaptureError) else "shared_cleanup_failed"}


def _read_agent_json(request: dict[str, Any]) -> dict[str, Any]:
    response = _read_agent_line(request)
    if not response:
        raise DailyError("daily runner requires a browser response on stdin")
    try:
        value = json.loads(response)
    except json.JSONDecodeError as exc:
        raise DailyError("daily browser response is invalid JSON") from exc
    if not isinstance(value, dict):
        raise DailyError("daily browser response must be a JSON object")
    return value


def _read_mailbox_json(request: dict[str, Any]) -> dict[str, Any]:
    """Accept the connector's send envelope without rewriting its receipt."""
    try:
        value = _read_agent_json(request)
    except DailyError as exc:
        raise EnrichmentDiagnosticError(
            "mailbox response is invalid; reconcile the exact claim before retry",
            category="contract_error", code="mailbox_response_invalid", stage="mailbox_response",
        ) from exc
    receipt = value.get("receipt")
    if (
        request.get("operation") == "send_mailbox_message"
        and "operation" not in value
        and isinstance(receipt, dict)
        and receipt.get("operation") == "send_mailbox_message"
    ):
        return {"operation": "send_mailbox_message", **value}
    return value


def _native_playback_failure_result(exc: EnrichmentDiagnosticError) -> dict[str, Any]:
    waiting_items = [
        {key: value for key, value in item.items() if key != "next_poll_not_before"}
        for item in getattr(exc, "waiting_items", [])
    ]
    return {
        "status": "waiting",
        "failure": {
            "category": exc.diagnostic_category,
            "code": exc.diagnostic_code,
            "stage": exc.diagnostic_stage,
            "retryable": True,
        },
        "waiting_count": len(waiting_items),
        "waiting_items": waiting_items,
    }


def _video_publication_context(
    item: dict[str, Any],
    state: dict[str, Any],
) -> DailyPublicationContext:
    """Bind a video decision to normalized request metadata.

    The provider manifest stores ``modified_at`` as epoch seconds, while the
    analysis request already exposes a timezone-aware publication time.  The
    request value is authoritative for publication; the epoch is only a
    compatibility fallback.
    """

    published_at = str(
        state.get("publication_time")
        or item.get("published_at")
        or ""
    ).strip()
    if not published_at:
        try:
            published_at = datetime.fromtimestamp(
                int(item["modified_at"]),
                tz=timezone.utc,
            ).isoformat(timespec="seconds")
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise DailyError(
                "subscription video lacks a publication timestamp"
            ) from exc
    evidence_sha256 = str(
        state.get("transcript_sha256")
        or state.get("episode_evidence_sha256")
        or state.get("evidence_sha256")
        or ""
    )
    if len(evidence_sha256) != 64:
        raise DailyError(
            "subscription video request lacks an evidence hash"
        )
    parts = item.get("parts") or [item]
    return DailyPublicationContext(
        adapter="subscription_video",
        source_identity=str(item["identity"]),
        publication_version=str(item["version_key"]),
        kol_id=(
            "kol-lucifer"
            if item["author"] == "路西法"
            else "kol-lv-xiaotong"
        ),
        source=str(item["source"]),
        source_published_at=published_at,
        media_types=("video",),
        source_parts=tuple(
            {
                "identity": str(part["identity"]),
                "version": str(part["version_key"]),
                "order": index,
                "size": int(part.get("size") or 0),
                "evidence_sha256": evidence_sha256,
            }
            for index, part in enumerate(parts, start=1)
        ),
    )


def _lv_publication_context(
    ingest: dict[str, Any],
    bundle_path: Path,
) -> DailyPublicationContext:
    """Build one source-neutral event, including an evidence-bound companion."""
    try:
        bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        decision_item = bundle["items"][0]
    except (OSError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise DailyError("Lv decision bundle is invalid") from exc
    parts = [{
        "identity": str(ingest["identity"]),
        "version": str(ingest["version_key"]),
        "order": 1,
        "size": int(Path(str(ingest["original_path"])).stat().st_size),
        "evidence_sha256": str(ingest["evidence_sha256"]),
    }]
    media_types = [str(ingest["media_type"])]
    relationship = decision_item.get("episode_relationship")
    if (
        ingest.get("media_type") == "pdf"
        and isinstance(relationship, dict)
        and relationship.get("document_role") == "video_summary"
        and relationship.get("primary_source_status") == "complete"
        and (
            relationship.get("semantic_comparison") or {}
        ).get("substantive_new_points") is True
    ):
        related = relationship.get("related_source_part")
        if not isinstance(related, dict):
            raise DailyError("Lv PDF companion source part is invalid")
        parts.append({
            "identity": str(related.get("identity") or ""),
            "version": str(related.get("version_key") or ""),
            "order": 2,
            "size": int(related.get("size") or 0),
            "evidence_sha256": str(
                related.get("transcript_sha256")
                or related.get("evidence_sha256")
                or ""
            ),
        })
        media_types.append(str(related.get("media_type") or "video"))
    if any(
        not part["identity"]
        or not part["version"]
        or not re.fullmatch(r"[0-9a-f]{64}", part["evidence_sha256"])
        for part in parts
    ):
        raise DailyError("Lv publication source parts are incomplete")
    if len(parts) > 1:
        source_identity = hashlib.sha256(
            ("lv-source-neutral-episode\n" + _canonical([
                {"identity": row["identity"]} for row in parts
            ])).encode("utf-8")
        ).hexdigest()
        publication_version = hashlib.sha256(
            (source_identity + "\n" + _canonical([
                {
                    "version": row["version"],
                    "evidence_sha256": row["evidence_sha256"],
                }
                for row in parts
            ])).encode("utf-8")
        ).hexdigest()
    else:
        source_identity = str(ingest["identity"])
        publication_version = str(ingest["version_key"])
    return DailyPublicationContext(
        adapter="lv_text_image",
        source_identity=source_identity,
        publication_version=publication_version,
        kol_id="kol-lv-xiaotong",
        source="吕晓彤订阅",
        source_published_at=str(ingest["published_at"]),
        media_types=tuple(dict.fromkeys(media_types)),
        source_parts=tuple(parts),
    )


def _lv_suppressed_companion_terminal(
    relationship: dict[str, Any],
) -> dict[str, Any]:
    effects = relationship.get("business_effects") or {}
    if (
        relationship.get("status") != "completed"
        or relationship.get("route") != "companion_suppressed"
        or not str(relationship.get("identity") or "")
        or not str(relationship.get("version_key") or "")
        or effects != {
            "report": "not_created",
            "notification": "not_created",
            "book_kol_us": "not_created",
            "durable_knowledge": "not_created",
        }
    ):
        raise DailyError("suppressed Lv companion terminal is incomplete")
    identity = str(relationship["identity"])
    version = str(relationship["version_key"])
    return {
        "kind": "source_event",
        "event_id": identity,
        "source_binding": {
            "source_identity": identity,
            "publication_version": version,
        },
        "content_value": {
            "status": "low_density",
            "reason": (
                "完整主视频已覆盖该伴随摘要，且语义比较确认没有新增观点。"
            ),
        },
        "gray_report": {"status": "not_created"},
        "alert": {"status": "not_created"},
        "book_kol_us": {
            "book": "KOL-US",
            "paper_only": True,
            "status": "no_trade",
            "reason": "同一真实事件已完成纸面终态；伴随摘要不重复建仓。",
        },
        "knowledge_effect": {
            "status": "no_reusable_knowledge",
            "reason": "完整主视频已覆盖该摘要，未形成新增知识。",
        },
        "relationship_receipt_sha256": hashlib.sha256(
            _canonical(relationship).encode("utf-8")
        ).hexdigest(),
        "coordinator_source_video_bytes": 0,
    }


def _sender(title: str, body: str) -> dict[str, str]:
    result = notify(title, body, macos=False, audience="kol")
    if not isinstance(result, dict):
        raise DailyError("KOL notification relay returned an invalid result")
    return {str(key): str(value) for key, value in result.items()}


def _standalone_writer_result(adapter: str, runner) -> dict[str, Any]:
    """Keep manual source/maintenance commands on the writer contract."""

    user_action: dict[str, str] | None = None
    try:
        outcome = runner()
    except UserActionBlocker as exc:
        identity = f"{adapter}:source"
        user_action = {
            "action": exc.action,
            "blocker_identity": f"{adapter}:{exc.blocker_key}",
            "dedup_key": f"{adapter}:{exc.blocker_key}",
        }
        waiting_items = exc.waiting_items or [{
            "identity": identity,
            "stage": "external_authorization",
            "user_action_required": True,
            **user_action,
        }]
        outcome = {
            "status": "waiting",
            "user_action_required": True,
            "waiting_count": len(waiting_items),
            "waiting_items": waiting_items,
        }
        if exc.claim_receipt_summary is not None:
            outcome["claim_receipt_summary"] = exc.claim_receipt_summary
    except SemanticInputUnavailable as exc:
        outcome = {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [exc.request] if exc.request else [{
                "stage": "semantic_input",
                "failure": {
                    "category": "input_error",
                    "code": "semantic_input_unavailable",
                    "stage": "semantic_input",
                    "retryable": True,
                },
            }],
        }
    except NativePlaybackInputTimeout as exc:
        outcome = _native_playback_failure_result(exc)
    except EnrichmentDiagnosticError as exc:
        outcome = _native_playback_failure_result(exc)
    except EnrichmentError:
        outcome = {
            "status": "waiting",
            "failure": {
                "category": "source_error",
                "code": "standalone_source_error",
                "stage": "source_run",
                "retryable": True,
            },
        }
    except Exception:
        outcome = {
            "status": "waiting",
            "failure": {
                "category": "code_error",
                "code": "standalone_runner_exception",
                "stage": "standalone_run",
                "retryable": True,
            },
        }
    if not isinstance(outcome, dict):
        outcome = {
            "status": "waiting",
            "failure": {
                "category": "schema_error",
                "code": "standalone_result_invalid",
                "stage": "standalone_run",
                "retryable": True,
            },
        }
    progress = normalize_source_result(
        adapter,
        outcome,
        failure_revision=_writer_failure_revision(),
        provider_contract_version="xiaocao_writer_v1",
        user_action=user_action,
    )
    return {
        **{key: value for key, value in outcome.items() if key != "retryable"},
        "resume_policy": progress.next_action,
        "writer_progress": progress.to_dict(),
    }


def _classified_source(name: str, runner):
    def run():
        try:
            return runner()
        except SemanticInputUnavailable as exc:
            request = exc.request
            if request.get("analysis_request_path") and exc.field == "bundle_path":
                waiting_item = _semantic_waiting_item(
                    request,
                    identity=str(request.get("identity") or request.get("source_identity") or ""),
                    version_key=str(request.get("version_key") or request.get("source_version_key") or ""),
                    name=str(request.get("title") or request.get("name") or ""),
                    author=str(request.get("author") or ""),
                )
                waiting_item.update(response_field=exc.field, input_error=str(exc))
                outcome = {
                    "status": "waiting",
                    "waiting_count": 1,
                    "waiting_items": [waiting_item],
                }
                progress = normalize_source_result(
                    name, outcome,
                    failure_revision=_writer_failure_revision(),
                    provider_contract_version="xiaocao_writer_v1",
                )
                return {**outcome, "writer_progress": progress.to_dict()}
            raise TransientSourceError(
                "semantic input unavailable",
                category="input_error",
                code="semantic_input_unavailable",
                stage="semantic_input",
            ) from exc
        except NativePlaybackInputTimeout as exc:
            return _native_playback_failure_result(exc)
        except DailyError:
            raise
        except EnrichmentError as exc:
            message = str(exc)
            if message == "Lv subscription share URL is invalid":
                raise UserActionBlocker(
                    "lv-share-url-invalid",
                    "请更新 xiaocao.yaml 中吕晓彤唯一百度分享链接。",
                ) from exc
            if message == "Lv subscription share code is missing":
                raise UserActionBlocker(
                    "lv-share-code-missing",
                    "请补全 xiaocao.yaml 中吕晓彤唯一百度分享提取码。",
                ) from exc
            if message == "Lv subscription share is expired":
                raise UserActionBlocker(
                    "lv-share-expired",
                    "请更新 xiaocao.yaml 中吕晓彤唯一百度分享链接和提取码；当前分享页已失效。",
                ) from exc
            if message == "subscription share authorization requires user confirmation":
                raise UserActionBlocker(
                    f"{name}-share-authorization",
                    "请在已授权百度网盘页面完成当前分享的访问确认，并保持既有"
                    " OpenCLI 会话可访问；完成后下一小时会复核同一来源。",
                ) from exc
            diagnostic_code = str(
                getattr(exc, "diagnostic_code", "")
            )
            if (isinstance(exc, EnrichmentDiagnosticError)
                and exc.diagnostic_stage == "recorded_catalog"):
                return _native_playback_failure_result(exc)
            if (
                isinstance(exc, EnrichmentDiagnosticError)
                and exc.diagnostic_stage in {
                    "native_playback_input", "native_playback_window_close",
                    "recorded_catalog",
                }
                and getattr(exc, "waiting_items", None)
            ):
                return _native_playback_failure_result(exc)
            if diagnostic_code == "mini_program_consent_required":
                raise UserActionBlocker(
                    "xiaocao-mini-program-consent",
                    "目标小程序显示需确认的协议或授权；请确认当前页面的同意操作，"
                    "Agent 将勾选、同意并读回后续页面，继续原采集任务。"
                    "这不是微信手机登录失败。",
                ) from exc
            if diagnostic_code == "wechat_client_login_required":
                raise UserActionBlocker(
                    "xiaocao-wechat-client-login",
                    "本机微信客户端显示“需在手机上完成登录”；这不是小鹅通"
                    "账号或课程口令问题。完成微信客户端登录后保持目标课程可访问，"
                    "系统会复核同一任务并继续。",
                ) from exc
            if diagnostic_code == "recorded_course_account_login_required":
                waiting = getattr(exc, "waiting_items", None) or []
                identity = waiting[0].get("identity") if len(waiting) == 1 else None
                raise UserActionBlocker(
                    f"xiaocao-recorded-course-login:{identity}" if identity
                    else "xiaocao-recorded-course-login",
                    "当前 Edge 中的小鹅通/eLink 历史录播需要重新登录或加入学习。"
                    "请在现有 xiaocao-recorded-course 页面完成正常账号操作；"
                    "无需把账号、密码或验证码提供给 Agent。完成后系统会续办"
                    "同一课程和 capture，不会重新创建任务。",
                    waiting_items=getattr(exc, "waiting_items", None),
                ) from exc
            if diagnostic_code == "mac_locked_manual_unlock_required":
                raise UserActionBlocker(
                    "xiaocao-mac-unlock",
                    "本机 Mac 已锁定，请手动解锁。原采集身份和任务已保留；"
                    "当前输入等待结束，不继续占用采集执行槽。",
                ) from exc
            if diagnostic_code == "provider_authentication_required":
                raise UserActionBlocker(
                    f"{name}-provider-authentication",
                    "请在已授权百度网盘页面重新完成登录或访问授权，并保持既有"
                    " OpenCLI 会话可访问；完成后下一小时会复核同一来源。",
                ) from exc
            if diagnostic_code == "provider_captcha_required":
                raise UserActionBlocker(
                    f"{name}-provider-captcha",
                    "请在已授权百度网盘页面完成验证码和访问授权，并保持既有"
                    " OpenCLI 会话可访问；"
                    "完成后下一小时会复核同一来源。",
                ) from exc
            if message in {
                "OpenCLI session is not authenticated",
                "OpenCLI login is required",
            }:
                raise UserActionBlocker(
                    f"{name}-opencli-login",
                    "请在已授权浏览器中重新登录百度网盘，并保持既有 OpenCLI 会话可访问。",
                ) from exc
            if message == "captcha_required":
                raise UserActionBlocker(
                    f"{name}-captcha",
                    "请在已授权百度网盘页面完成验证码，然后等待下一小时自动恢复。",
                ) from exc
            if message == "wechat_official_captcha_required":
                raise UserActionBlocker(
                    "wechat-official-opencli-captcha",
                    "请在远端现有 OpenCLI Edge 会话中打开对应公众号文章并完成"
                    "微信验证；不要新建抓取器或循环重试。完成后保持该会话可用，"
                    "下一小时会重新验收同一文章。",
                ) from exc
            if message == "wechat_official_comment_authentication_required":
                raise UserActionBlocker(
                    "wechat-official-comment-authentication",
                    "这篇公众号文章把完整正文放在评论区，公共 OpenCLI 页面没有"
                    "读取评论所需的微信会话。请在已登录微信中打开该文章评论区，"
                    "并把作者发布的完整正文转交给当前 KOL 流程；remote writer "
                    "不会启动本地 WeChat capture 或用不完整正文发布。",
                ) from exc
            if message == (
                "Lv cloud transfer did not materialize after bounded "
                "exact reconciliation"
            ):
                raise UserActionBlocker(
                    "lv-cloud-transfer-not-materialized",
                    "转存点击已达到本对象的重试边界，但尚无成功回执，目标目录和"
                    "全局精确搜索均未找到文件。这不是已确认转存，也不代表百度权限"
                    "不足；外部结果仍不确定，保留账本并停止追加点击，只读对账。",
                ) from exc
            if message == "Lv cloud transfer was rejected by provider":
                raise UserActionBlocker(
                    "lv-cloud-transfer-provider-rejected",
                    "百度网盘明确拒绝了吕晓彤视频转存。请检查网盘容量、"
                    "会员文件大小或转存上限；代理不会绕过提供方拒绝或要求用户"
                    "代做，处理提供方状态后由代理只读对账；目标目录为"
                    " /课程/自己的课/吕晓彤。",
                ) from exc
            raise TransientSourceError(
                message,
                category=str(
                    getattr(exc, "diagnostic_category", "source_error")
                ),
                code=str(
                    getattr(exc, "diagnostic_code", "source_temporarily_unavailable")
                ),
                stage=str(getattr(exc, "diagnostic_stage", "source_run")),
            ) from exc

    return run


def _next_source_poll_not_before() -> str:
    """Bound a provider retry to the next local wall-clock hour."""

    observed = datetime.now().astimezone()
    deadline = (observed + timedelta(hours=1)).replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    return deadline.isoformat(timespec="seconds")


def _classified_narrow_source(name: str, runner):
    def run(surface: str):
        user_action: dict[str, str] | None = None
        try:
            outcome = _classified_source(name, lambda: runner(surface))()
        except UserActionBlocker as exc:
            user_action = {
                "action": exc.action,
                "blocker_identity": exc.blocker_key,
                "dedup_key": exc.blocker_key,
            }
            waiting_items = exc.waiting_items or [{
                "identity": f"{name}:source",
                "stage": "external_authorization",
                "user_action_required": True,
                **user_action,
            }]
            outcome = {
                "status": "waiting",
                "user_action_required": True,
                "waiting_count": len(waiting_items),
                "waiting_items": waiting_items,
            }
            if exc.claim_receipt_summary is not None:
                outcome["claim_receipt_summary"] = (
                    exc.claim_receipt_summary
                )
        except TransientSourceError as exc:
            failure = exc.diagnostic()
            resume_identity = _exact_progress_surface(name, surface)
            waiting_item = {
                "identity": (
                    "source"
                    if resume_identity == "source"
                    else resume_identity
                ),
                "stage": failure["stage"],
                "failure": failure,
            }
            if failure["category"] in {
                "provider_error",
                "timeout",
                "transport_error",
            } or (
                failure["category"], failure["code"]
            ) in BOUNDED_SOURCE_FAILURES:
                waiting_item["next_poll_not_before"] = (
                    _next_source_poll_not_before()
                )
            outcome = {
                "status": "waiting",
                "failure": failure,
                "waiting_items": [waiting_item],
            }
        except SourceExecutionBusy:
            raise
        except Exception:
            # No provider outcome can be inferred from an unexpected exception.
            # Preserve the exact original and require effect readback before retry.
            identity = _exact_progress_surface(name, surface)
            identity = f"{name}:source" if identity == "source" else identity
            failure = {"category": "code_error",
                       "code": "unhandled_source_exception",
                       "stage": "source_run", "retryable": True}
            progress = _source_failure_repair_progress(
                adapter=name, item={"identity": identity},
                affected_items=[{"identity": identity}],
                failure=failure, failure_audit={"claim_status": "unknown"},
                provider_contract_version="xiaocao_writer_v1",
                targeted_test_profile=f"kol_{name}_source_run",
            )
            outcome = {
                "status": "waiting",
                "failure": failure,
                "writer_progress": progress.to_dict(),
                "resume_policy": progress.next_action,
            }
        if outcome.get("failure") and not outcome.get("waiting_items"):
            identity = _exact_progress_surface(name, surface)
            outcome = {**outcome, "waiting_items": [{
                "identity": f"{name}:source" if identity == "source" else identity,
                "stage": outcome["failure"]["stage"],
            }]}
        if isinstance(outcome.get("writer_progress"), dict):
            return outcome
        progress = normalize_source_result(
            name,
            outcome,
            failure_revision=_writer_failure_revision(),
            provider_contract_version="xiaocao_writer_v1",
            user_action=user_action,
        )
        return {
            **{key: value for key, value in outcome.items() if key != "retryable"},
            "resume_policy": progress.next_action,
            "writer_progress": progress.to_dict(),
        }

    return run


def _classified_progress_source(name: str, runner):
    def run(progress: WriterProgress):
        return _classified_source(name, lambda: runner(progress))()

    return run


def _source_cli_narrow_runner(runtime: "DailyRuntime", adapter: str):
    if adapter == "lv_text_image":
        return runtime.lv_narrow_resume
    if adapter == "subscription_video":
        return runtime.videos_narrow_resume
    if adapter == "xiaocao_wechat_live":
        return runtime.xiaocao_wechat_narrow_resume
    if adapter == "wechat_official_accounts":
        if getattr(getattr(runtime, "args", None), "local_capture", False):
            identity = getattr(runtime.args, "source_identity", None)
            if identity:
                return lambda surface: _adapter_scope_resume(
                    adapter, surface, lambda: runtime.wechat_official_reconcile_exact(identity),
                )
            return lambda surface: _adapter_scope_resume(
                adapter, surface, runtime.wechat_official_local,
            )
        return runtime.wechat_official_narrow_resume
    raise DailyError("source repair adapter has no CLI narrow resume")


def _local_capture_outcome(result: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Make an unfinished repair or human action visible to the scheduler."""
    if _completion_journal is not None:
        _completion_journal.observe(result)
    states = result.get("source_results") or [result]
    actions = []
    for state in states:
        progress = state.get("writer_progress") or {}
        status = progress.get("status")
        if status in {"repair_required", "user_action_required", "reconcile_required"}:
            actions.append({
                "identity": progress["item_identity"],
                "owner": progress["ownership"],
                "stage": progress["stage"],
                "status": status,
                "next_action": progress["next_action"],
                **({"repair_instruction": "在本次任务中核对原始来源与已有副作用，修复并验证后续办原课程。"}
                   if status == "repair_required" else {}),
                **({"action": progress["action"]} if status == "user_action_required" else {}),
                **({"failure": state["failure"]} if state.get("failure") else {}),
            })
    if actions:
        return {**result, "status": "action_required", "silent": False,
                "required_actions": actions}, 2
    if result.get("health") in {"degraded", "blocked"} or result.get("failure"):
        return {**result, "status": "action_required", "silent": False}, 2
    return result, 0


def _subscription_video_structured_progress(
    runtime: "DailyRuntime",
    identity: str,
) -> WriterProgress:
    service = SubscriptionVideoService(
        runtime.args.video_output_dir,
        config_path=runtime.args.config,
    )
    exact = _one_exact_pending(
        service.pending_items(),
        identity,
        label="video structured input",
    )
    if len(exact) != 1:
        raise DailyError("video structured input target is not pending")
    item = exact[0]
    request = _persisted_video_analysis_request(
        runtime.args.video_output_dir,
        item,
    )
    if request is None:
        raise DailyError("video structured input request is missing")
    waiting_item = _semantic_waiting_item(
        request,
        identity=str(item["identity"]),
        version_key=str(item["version_key"]),
        name=str(item.get("name") or ""),
        author=str(item.get("author") or "吕晓彤"),
    )
    progress = normalize_source_result(
        "subscription_video",
        {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [waiting_item],
        },
        failure_revision=_writer_failure_revision(),
        provider_contract_version="xiaocao_writer_v1",
    )
    if progress.status != "structured_input":
        raise DailyError("video structured input request did not normalize")
    return progress


def _lv_text_image_structured_progress(
    runtime: "DailyRuntime",
    identity: str,
) -> WriterProgress:
    service = runtime._lv_service_for_sweep()
    exact = _one_exact_pending(
        service.pending_items(),
        identity,
        label="Lv structured input",
    )
    if len(exact) != 1:
        raise DailyError("Lv structured input target is not pending")
    item = exact[0]
    request_path = (
        runtime.args.lv_output_dir
        / "artifacts"
        / str(item["version_key"])
        / "analysis_request.json"
    )
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DailyError("Lv structured input request is missing") from exc
    if (
        not isinstance(request, dict)
        or request.get("identity") != item.get("identity")
        or request.get("version_key") != item.get("version_key")
        or not re.fullmatch(
            r"[0-9a-f]{64}",
            str(request.get("evidence_sha256") or ""),
        )
    ):
        raise DailyError("Lv structured input request changed")
    request = {
        **request,
        "analysis_request_path": str(request_path.resolve()),
    }
    waiting_item = _semantic_waiting_item(
        request,
        identity=str(item["identity"]),
        version_key=str(item["version_key"]),
        name=str(item.get("name") or ""),
        author=str(item.get("author") or "吕晓彤"),
    )
    progress = normalize_source_result(
        "lv_text_image",
        {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [waiting_item],
        },
        failure_revision=_writer_failure_revision(),
        provider_contract_version="xiaocao_writer_v1",
    )
    if progress.status != "structured_input":
        raise DailyError("Lv structured input request did not normalize")
    return progress


def _source_cli_structured_input_binding(
    runtime: "DailyRuntime",
    adapter: str,
    identity: str,
) -> tuple[WriterProgress, Any]:
    if adapter == "lv_text_image":
        return (
            _lv_text_image_structured_progress(runtime, identity),
            runtime.lv_structured_input,
        )
    if adapter == "subscription_video":
        return (
            _subscription_video_structured_progress(runtime, identity),
            runtime.videos_structured_input,
        )
    raise DailyError("resume-source-input adapter has no exact CLI binding")


def _subscription_video_terminal_progress(
    runtime: "DailyRuntime",
    identity: str,
) -> WriterProgress:
    manifest = SubscriptionVideoService(
        runtime.args.video_output_dir,
        config_path=runtime.args.config,
    ).status()
    candidates = []
    for collection_name in ("items", "episodes"):
        collection = manifest.get(collection_name)
        if isinstance(collection, dict):
            candidate = collection.get(identity)
            if isinstance(candidate, dict):
                candidates.append(candidate)
    if len(candidates) != 1:
        raise DailyError("video terminal reconciliation target changed")
    item = candidates[0]
    result_sha256 = str(item.get("decision_result_sha256") or "")
    if (
        item.get("completed_version_key") != item.get("version_key")
        or not re.fullmatch(r"[0-9a-f]{64}", result_sha256)
    ):
        raise DailyError("video terminal reconciliation is not complete")
    return WriterProgress.reconcile_required(
        item_identity=identity,
        stage="business_terminal_reconciliation",
        effect_kind="source_terminal",
        claim_identity=(
            f"subscription_video_terminal:{identity}:{result_sha256}"
        ),
        readback_operation="read_subscription_video_terminal_receipts",
        claim_receipt_summary={
            "claim_count": 2,
            "receipt_count": 2,
            "uncertain_effect_count": 0,
        },
    )


def _lv_text_image_terminal_decision(
    runtime: "DailyRuntime",
    identity: str,
) -> dict[str, Any]:
    service = runtime._lv_service_for_sweep()
    item = (service.status().get("items") or {}).get(identity)
    if not isinstance(item, dict):
        raise DailyError("Lv terminal reconciliation target changed")
    version = str(item.get("version_key") or "")
    artifact_dir = (
        runtime.args.lv_output_dir / "artifacts" / version
    ).expanduser().resolve()
    state_path = artifact_dir / "decision_state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DailyError("Lv terminal decision state is incomplete") from exc
    result_path = Path(
        str(state.get("decision_result_path") or "")
    ).expanduser().resolve()
    result_sha256 = str(state.get("decision_result_sha256") or "")
    if (
        state.get("status") != "decided"
        or state.get("identity") != identity
        or state.get("version_key") != version
        or result_path != artifact_dir / "decision_result.json"
        or not result_path.is_file()
        or not re.fullmatch(r"[0-9a-f]{64}", result_sha256)
        or hashlib.sha256(result_path.read_bytes()).hexdigest()
        != result_sha256
    ):
        raise DailyError("Lv terminal decision receipt is incomplete")
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
        validate_decision_completion(result)
        terminal = dict(result["items"][0]["daily_terminal"])
        validate_source_event(terminal)
    except (
        OSError,
        json.JSONDecodeError,
        EnrichmentError,
        KeyError,
        IndexError,
        TypeError,
    ) as exc:
        raise DailyError("Lv terminal result lacks a valid daily receipt") from exc
    source_binding = terminal.get("source_binding") or {}
    if (
        terminal.get("event_id") != identity
        or source_binding.get("source_identity") != identity
        or source_binding.get("publication_version") != version
    ):
        raise DailyError("Lv terminal result changed its source binding")
    return {
        "item": item,
        "state": state,
        "terminal": terminal,
        "result_sha256": result_sha256,
    }


def _lv_text_image_terminal_progress(
    runtime: "DailyRuntime",
    identity: str,
) -> WriterProgress:
    decision = _lv_text_image_terminal_decision(runtime, identity)
    terminal = decision["terminal"]
    promoted = (terminal.get("gray_report") or {}).get("status") == "published"
    effect_count = 2 if promoted else 0
    return WriterProgress.reconcile_required(
        item_identity=identity,
        stage="business_terminal_reconciliation",
        effect_kind="source_terminal",
        claim_identity=(
            f"lv_text_image_terminal:{identity}:"
            f"{decision['result_sha256']}"
        ),
        readback_operation="read_lv_text_image_terminal_receipts",
        claim_receipt_summary={
            "claim_count": effect_count,
            "receipt_count": effect_count,
            "uncertain_effect_count": 0,
        },
    )


def _source_cli_terminal_binding(
    runtime: "DailyRuntime",
    adapter: str,
    identity: str,
) -> tuple[WriterProgress, Any]:
    if adapter == "lv_text_image":
        return (
            _lv_text_image_terminal_progress(runtime, identity),
            runtime.lv_terminal_reconcile,
        )
    if adapter == "subscription_video":
        return (
            _subscription_video_terminal_progress(runtime, identity),
            runtime.videos_terminal_reconcile,
        )
    raise DailyError(
        "reconcile-source-terminal adapter has no exact CLI binding"
    )


def _exact_progress_surface(adapter: str, surface: str) -> str:
    prefix = f"{adapter}:"
    value = str(surface or "")
    if not value.startswith(prefix) or value == prefix:
        raise DailyError(f"{adapter} narrow progress surface is invalid")
    value = value[len(prefix):]
    while value.startswith(prefix):
        value = value[len(prefix):]
    if not value:
        raise DailyError(f"{adapter} narrow progress surface is invalid")
    return value


def _adapter_scope_resume(adapter: str, surface: str, runner):
    if _exact_progress_surface(adapter, surface) != "source":
        raise DailyError(f"{adapter} cannot widen an exact narrow resume")
    return runner()


def _missing_progress_operation(adapter: str, operation: str):
    def missing(*_args, **_kwargs):
        raise DailyError(f"{adapter} lacks {operation} progress handler")

    return missing


def _one_exact_pending(
    rows: list[dict[str, Any]],
    identity: str | None,
    *,
    label: str,
) -> list[dict[str, Any]]:
    if identity is None:
        return rows
    exact = [
        row
        for row in rows
        if str(row.get("identity") or "") == identity
    ]
    if len(exact) != 1:
        raise DailyError(f"{label} target is not one exact pending item")
    return exact


def _lv_transfer_claim_binding(
    output_dir: Path,
    item: dict[str, Any],
) -> dict[str, str]:
    version = str(item.get("version_key") or "")
    identity = str(item.get("identity") or "")
    claim_path = output_dir / "claims" / f"lv_transfer_{version}.json"
    if not claim_path.is_file():
        return {}
    try:
        claim = json.loads(claim_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DailyError("Lv transfer claim is invalid") from exc
    claim_id = str(claim.get("claim_id") or "")
    if (
        not claim_id
        or str(claim.get("source_identity") or "") != identity
        or str(claim.get("source_version_key") or "") != version
    ):
        raise DailyError("Lv transfer claim binding changed")
    return {
        "effect_kind": "cloud_transfer",
        "claim_identity": f"lv_transfer:{version}:{claim_id}",
        "readback_operation": "read_lv_transfer_claim_receipt",
    }


def _lv_transfer_blocked_item_projection(
    output_dir: Path,
    items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Expose blocked Lv objects without touching their external claims."""

    blocked_items: list[dict[str, Any]] = []
    for item in items:
        if (
            item.get("source") != LV_SOURCE
            or item.get("media_type") != "video"
        ):
            continue
        version = str(item.get("version_key") or "")
        claim_path = output_dir / "claims" / f"lv_transfer_{version}.json"
        if not claim_path.is_file():
            continue
        try:
            claim = json.loads(claim_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DailyError("Lv transfer claim is invalid") from exc
        if (
            not str(claim.get("claim_id") or "")
            or str(claim.get("source_identity") or "")
            != str(item.get("identity") or "")
            or str(claim.get("source_version_key") or "") != version
        ):
            raise DailyError("Lv transfer claim binding changed")
        if claim.get("status") != "blocked":
            continue
        blocker_key = str(claim.get("blocker_key") or "")
        if blocker_key not in {
            "lv-cloud-transfer-not-materialized",
            "lv-cloud-transfer-provider-rejected",
        }:
            continue
        side_effect_uncertain = (
            claim.get("side_effect_uncertain") is True
            or claim.get("provider_outcome") == "unobserved"
        )
        blocked_items.append({
            "identity": str(item.get("identity") or ""),
            "version_key": version,
            "name": str(item.get("name") or ""),
            "stage": str(
                claim.get("stage") or "cloud_transfer_confirmation"
            ),
            "status": "blocked",
            "blocker_key": blocker_key,
            "reconciliation_status": str(
                claim.get("reconciliation_status") or ""
            ),
            "trigger_attempt": int(claim.get("trigger_attempt") or 0),
            "trigger_attempt_maximum": int(claim.get("trigger_attempt_maximum") or 2),
            "provider_outcome": str(claim.get("provider_outcome") or "unknown"),
            "authorized_recovery_consumed": claim.get("authorized_recovery_consumed") is True,
            "side_effect_uncertain": side_effect_uncertain,
        })
    blocked_items.sort(
        key=lambda row: (
            -int(next(
                (
                    item.get("remote_activity_at")
                    or item.get("modified_at")
                    or 0
                    for item in items
                    if str(item.get("identity") or "") == row["identity"]
                ),
                0,
            )),
            row["name"],
        )
    )
    return blocked_items, {
        "claim_count": len(blocked_items),
        "receipt_count": 0,
        "uncertain_effect_count": sum(
            int(row["side_effect_uncertain"])
            for row in blocked_items
        ),
    }


def _lv_transfer_user_action_blocker(
    output_dir: Path,
    pending: list[dict[str, Any]],
    current: dict[str, Any],
    *,
    blocker_key: str,
    action: str,
) -> UserActionBlocker:
    blocked_items, summary = _lv_transfer_blocked_item_projection(
        output_dir,
        pending,
    )
    if not blocked_items:
        blocked_items = [{
            "identity": str(current.get("identity") or ""),
            "version_key": str(current.get("version_key") or ""),
            "name": str(current.get("name") or ""),
            "stage": "cloud_transfer_confirmation",
            "status": "blocked",
            "blocker_key": blocker_key,
            "side_effect_uncertain": (
                blocker_key != "lv-cloud-transfer-provider-rejected"
            ),
        }]
        summary = {
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 1,
        }
    return UserActionBlocker(
        blocker_key,
        action,
        waiting_items=[{
            "identity": "subscription_video:source",
            "stage": "cloud_transfer_confirmation",
            "user_action_required": True,
            "blocked_items": blocked_items,
        }],
        claim_receipt_summary=summary,
    )


def _reconciliation_result(
    progress: WriterProgress,
    outcome: dict[str, Any],
) -> dict[str, Any]:
    if outcome.get("events"):
        raise DailyError(
            "authoritative readback must not replay an external business effect"
        )
    evidence_sha256 = hashlib.sha256(
        _canonical(outcome).encode("utf-8")
    ).hexdigest()
    return {
        "outcome": outcome,
        "reconciliation_receipt": {
            "event": "reconciliation_completed",
            "claim_identity": progress.details["claim_identity"],
            "readback_operation": progress.details["readback_operation"],
            "readback_evidence_sha256": evidence_sha256,
            "external_business_effects_replayed": False,
        },
    }


def _reconciliation_pending(progress: WriterProgress) -> dict[str, Any]:
    return {
        "status": "waiting",
        "waiting_count": 1,
        "waiting_items": [{
            "identity": progress.item_identity,
            "stage": progress.stage,
            "failure": {
                "category": "uncertain_state",
                "code": "authoritative_readback_still_uncertain",
                "stage": progress.stage,
                "retryable": False,
            },
        }],
        "writer_progress": progress.to_dict(),
    }


def _consume_structured_input(
    progress: WriterProgress,
    runner,
) -> dict[str, Any]:
    state: dict[str, Any] = {"progress": progress, "receipt": None}
    token = _STRUCTURED_INPUT_STATE.set(state)
    try:
        outcome = runner()
    finally:
        _STRUCTURED_INPUT_STATE.reset(token)
    receipt = state.get("receipt")
    if not isinstance(receipt, dict):
        raise DailyError(
            "structured input handler did not consume its bound response"
        )
    return {
        "outcome": outcome,
        "structured_input_receipt": receipt,
    }


def _cloud_handoff_binding(
    result: dict[str, Any],
    *,
    stage: str = "cloud_handoff",
) -> tuple[str, str] | None:
    rows = result.get("source_results")
    if not isinstance(rows, list):
        rows = [result]
    bindings: list[tuple[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("name") not in {None, "xiaocao_wechat_live"}:
            continue
        waiting_items = row.get("waiting_items")
        if not isinstance(waiting_items, list):
            continue
        for item in waiting_items:
            if not isinstance(item, dict) or item.get("stage") != stage:
                continue
            if stage == "compressed_capture" and item.get("status") != "downloading":
                continue
            identity = str(item.get("identity") or "")
            capture_job_id = str(item.get("capture_job_id") or "")
            if not identity or not capture_job_id:
                raise DailyError("cloud handoff wait lacks an exact binding")
            bindings.append((identity, capture_job_id))
    if len(bindings) > 1:
        raise DailyError("capture-local found multiple cloud handoff bindings")
    return bindings[0] if bindings else None


def _human_playback_wait(result: dict[str, Any]) -> dict[str, Any] | None:
    rows = []
    for outcome in result.get("source_results", [result]):
        if isinstance(outcome, dict) and outcome.get("name") in {None, "xiaocao_wechat_live"}:
            rows.extend(row for row in outcome.get("waiting_items", [])
                        if isinstance(row, dict) and row.get("stage") == "human_playback")
    if not rows:
        return None
    if len(rows) != 1 or rows[0].get("operator") != "human":
        raise DailyError("human playback wait is ambiguous")
    row = rows[0]
    if not row.get("identity") or not row.get("capture_job_id"):
        raise DailyError("human playback wait lacks an exact binding")
    due = datetime.fromisoformat(row["next_poll_not_before"])
    if due.tzinfo is None:
        raise DailyError("human playback poll deadline is naive")
    return row


def _follow_cloud_handoff(
    runtime: "DailyRuntime",
    sweep_result: dict[str, Any],
    *,
    coordinator: DailyCoordinator | None = None,
) -> dict[str, Any] | None:
    if coordinator is not None and (
        _human_playback_wait(sweep_result) is not None
        or _cloud_handoff_binding(sweep_result, stage="compressed_capture") is not None
        or _cloud_handoff_binding(sweep_result) is not None
    ):
        with coordinator._source_locked("xiaocao_wechat_live"):
            return _follow_cloud_handoff(runtime, sweep_result)
    human_wait = _human_playback_wait(sweep_result)
    if human_wait is not None:
        from xiaocao.yangsheng.capture import lifecycle_lease
        original = (human_wait["identity"], human_wait["capture_job_id"])
        # Other capture owners must not close the listener while the human plays.
        # Release before the normal download/upload cleanup takes its exclusive lease.
        while human_wait is not None:
            due = datetime.fromisoformat(human_wait["next_poll_not_before"])
            remaining = max(0, (due - datetime.now(timezone.utc)).total_seconds())
            if remaining:
                with lifecycle_lease():
                    _cloud_handoff_sleep(min(60, remaining))
                continue
            sweep_result = runtime.xiaocao_wechat(only_identity=original[0])
            human_wait = _human_playback_wait(sweep_result)
            if human_wait is not None:
                if (human_wait["identity"], human_wait["capture_job_id"]) != original:
                    raise DailyError("human playback follow-up changed its binding")
                continue
            if sweep_result.get("handoff_dispatched") or sweep_result.get("already_completed"):
                return sweep_result
            next_binding = (_cloud_handoff_binding(sweep_result, stage="compressed_capture")
                            or _cloud_handoff_binding(sweep_result))
            if next_binding != original:
                raise DailyError("human playback follow-up lost its exact binding")
    # A running download is not a terminal result. Keep the same PTY alive
    # through compression, cleanup, upload and its structured mailbox receipt.
    # Never turn an awaiting-playback result into repeated UI activation.
    capture_binding = _cloud_handoff_binding(
        sweep_result, stage="compressed_capture",
    )
    if capture_binding is not None:
        identity, capture_job_id = capture_binding
        while True:
            _cloud_handoff_sleep(CLOUD_HANDOFF_POLL_SECONDS)
            sweep_result = runtime.xiaocao_wechat(only_identity=identity)
            if sweep_result.get("handoff_dispatched") or sweep_result.get("already_completed"):
                return sweep_result
            cloud_binding = _cloud_handoff_binding(sweep_result)
            if cloud_binding is not None:
                if cloud_binding != capture_binding:
                    raise DailyError("capture follow-up changed its cloud binding")
                break
            if _cloud_handoff_binding(
                sweep_result, stage="compressed_capture",
            ) != capture_binding:
                waiting = sweep_result.get("waiting_items") or []
                if len(waiting) == 1 and isinstance(waiting[0], dict):
                    item = waiting[0]
                    same = (item.get("identity"), item.get("capture_job_id")) == capture_binding
                    if same and item.get("stage") == "compressed_capture":
                        if item.get("status") == "awaiting_capture":
                            # A failed candidate returned to its original source job.
                            # Keep the PTY for that job's next structured input.
                            continue
                        if item.get("status") == "awaiting_playback":
                            return sweep_result
                raise DailyError("capture follow-up lost its running download binding")
    binding = _cloud_handoff_binding(sweep_result)
    if binding is None:
        return None
    identity, capture_job_id = binding
    while True:
        result = runtime.xiaocao_cloud_handoff(identity, capture_job_id)
        if result.get("handoff_dispatched") or result.get("already_completed"):
            return result
        current = _cloud_handoff_binding(result)
        if current != binding:
            raise DailyError("cloud handoff follow-up lost its exact binding")
        _cloud_handoff_sleep(CLOUD_HANDOFF_POLL_SECONDS)


def _capture_catalogue_queue(runtime: "DailyRuntime", coordinator: DailyCoordinator, *, slot: str) -> dict[str, Any]:
    """Drain website sources serially under the same local source ownership."""
    source = "xiaocao_wechat_live"
    from xiaocao.kol.recorded_flow import catalogue_delivery_mode, catalogue_discovery_enabled

    config_path = runtime.args.xiaocao_wechat_output_dir.parent / "native_share_bridge.json"
    if not catalogue_discovery_enabled(config_path):
        return {"status": "disabled"}
    with coordinator._source_locked(source):
        if not catalogue_discovery_enabled(config_path):
            return {"status": "disabled"}
        local_media = catalogue_delivery_mode(config_path) == "local_media"
        surface = f"{source}:source"
        adapter_blocker = coordinator.convergence.active_progress(source, narrow_resume_surface=surface)
        adapter_closure = coordinator.convergence.pending_resume(source, narrow_resume_surface=surface)
        if adapter_blocker is not None or adapter_closure is not None:
            progress = adapter_blocker if adapter_blocker is not None else adapter_closure[0]
            return {"status": "waiting", "code": "source_level_reconciliation_required",
                    "writer_progress": progress.to_dict()}
        if not slot:
            raise DailyError("catalogue queue has no acquired schedule slot")
        def notify_if_needed(result):
            progress = WriterProgress.from_dict(result["writer_progress"])
            if progress.status == "user_action_required":
                result["notification_sent"] = coordinator.notify_user_action(
                    source=source, blocker_key=str(progress.details["blocker_identity"]),
                    action=str(progress.details["action"]), blocker_sender=_sender,
                )
            return progress

        results = []

        def drain(identities):
            for identity in identities:
                active = coordinator.convergence.active_progress(source, item_identity=identity)
                closure = coordinator.convergence.pending_resume(source, item_identity=identity)
                if active is not None or closure is not None:
                    repair = active if active is not None else closure[0]
                    results.append({
                        "status": "waiting", "identity": identity,
                        "code": "same_item_repair_pending" if active is not None else "same_item_resume_pending",
                        "writer_progress": repair.to_dict(),
                    })
                    continue
                def capture(surface):
                    if not local_media:
                        return runtime.xiaocao_wechat_narrow_resume(surface)
                    outcome = runtime.xiaocao_catalogue_media_for_identity(identity)
                    if outcome.get("status") == "media_validated":
                        return {**outcome, "status": "no_update", "local_media_validated": True}
                    return outcome

                result = _classified_narrow_source(source, capture)(f"{source}:{identity}")
                progress = notify_if_needed(result)
                coordinator.record_catalogue_capture_progress(source, result, slot=slot)
                if (not local_media and progress.status == "wait_until" and (
                    _cloud_handoff_binding(result) or _cloud_handoff_binding(result, stage="compressed_capture")
                )):
                    result = _classified_narrow_source(
                        source, lambda _surface: _follow_cloud_handoff(runtime, result) or result,
                    )(f"{source}:{identity}")
                    notify_if_needed(result)
                    coordinator.record_catalogue_capture_progress(source, result, slot=slot)
                results.append(result)
                if result.get("handoff_dispatched") or result.get("already_completed") or result.get("local_media_validated"):
                    continue
                waits = result.get("waiting_items") or []
                if (len(waits) == 1 and waits[0].get("code") in {
                    "replay_check_not_due", "recording_not_published", "catalogue_resource_already_owned",
                }):
                    continue
                return False
            return True

        bound = runtime.xiaocao_catalogue_bound()
        if not drain(bound):
            return {"status": "waiting", "results": results}

        pending = _classified_narrow_source(
            source, lambda _surface: {**runtime.xiaocao_catalogue_pending(), "status": "no_update"},
        )(f"{source}:source")
        if "catalogue_pending" not in pending:
            notify_if_needed(pending)
            coordinator.record_catalogue_capture_progress(source, pending, slot=slot)
            return {**pending, "results": results}

        coordinator.clear_catalogue_login_notice(source, slot=slot)
        drain(identity for identity in pending["catalogue_pending"] if identity not in bound)
        waiting = pending["catalogue_held"] or pending.get("catalogue_unresolved") or any(
            not (item.get("handoff_dispatched") or item.get("already_completed") or item.get("local_media_validated"))
            for item in results
        )
        changed = any(not (item.get("local_media_validated") and item.get("existing_media")) for item in results)
        return {
            "status": "waiting" if waiting else "completed" if changed else "no_update",
            "delivery_mode": "local_media" if local_media else "handoff",
            "results": results, "held": pending["catalogue_held"],
            "unresolved": pending.get("catalogue_unresolved", []),
        }


def _remote_runtime_path() -> str:
    """Find installed browser tools without depending on a login shell."""
    path = capture_runtime_environment()["PATH"]
    if shutil.which("npx", path=path) is not None:
        return path
    paths = path.split(os.pathsep)
    versions = []
    for directory in (Path.home() / ".nvm/versions/node").glob("v*/bin"):
        version = directory.parent.name.removeprefix("v").split(".")
        if not all(part.isdigit() for part in version):
            continue
        if all(
            (directory / name).is_file() and os.access(directory / name, os.X_OK)
            for name in ("node", "npx")
        ):
            versions.append((tuple(map(int, version)), directory))
    for _, directory in sorted(versions, reverse=True):
        if str(directory) not in paths:
            paths.append(str(directory))
    return os.pathsep.join(paths)


class DailyRuntime:
    def __init__(self, args: argparse.Namespace):
        os.environ["PATH"] = _remote_runtime_path()
        self.args = args
        self._client: LiangHuiMcpClient | None = None
        self.publications = PublicationLedger(args.output_dir / "publications")
        self._lv_service: LvSubscriptionService | None = None
        self._lv_listing: dict[str, Any] | None = None
        self._lv_listing_error: EnrichmentError | None = None

    def _lianghui_client(self) -> LiangHuiMcpClient:
        client = getattr(self, "_client", None)
        if client is None:
            client = (
                LiangHuiMcpClient.from_config(self.args.lianghui_config)
                if self.args.lianghui_config is not None
                else LiangHuiMcpClient.from_config()
            )
            self._client = client
        return client

    def _mailbox(self) -> LiangHuiMailboxClient:
        return LiangHuiMailboxClient(
            MailboxLedger(self.args.mailbox_output_dir),
            exchange=_read_mailbox_json,
        )

    @staticmethod
    def _mailbox_terminal_progress(
        handoff_id: str,
        result: dict[str, Any],
    ) -> WriterProgress:
        """Bind the source terminal to the mailbox ack progress snapshot."""

        raw_progress = result.get("writer_progress")
        if isinstance(raw_progress, dict):
            progress = WriterProgress.from_dict(raw_progress)
            if progress.status != "terminal":
                raise DailyError(
                    "completed mailbox result has non-terminal writer progress"
                )
            return progress

        events = result.get("events")
        if (
            not isinstance(events, list)
            or len(events) != 1
            or not isinstance(events[0], dict)
        ):
            raise DailyError(
                "completed mailbox result lacks one source terminal event"
            )
        terminal = events[0]
        validate_source_event(terminal)

        def terminal_status(field: str) -> str:
            value = terminal.get(field)
            if not isinstance(value, dict):
                raise DailyError(
                    f"mailbox source terminal lacks {field} status"
                )
            status = str(value.get("status") or "")
            if not status or status == "not_applicable":
                raise DailyError(
                    f"mailbox source terminal has invalid {field} status"
                )
            return status

        content = terminal.get("content_value")
        if not isinstance(content, dict):
            raise DailyError("mailbox source terminal lacks content value")
        content_status = str(content.get("status") or "")
        if not content_status or content_status == "not_applicable":
            raise DailyError("mailbox source terminal has invalid content status")

        gray_status = terminal_status("gray_report")
        alert_status = terminal_status("alert")
        book_status = terminal_status("book_kol_us")
        knowledge_status = terminal_status("knowledge_effect")
        inferred_effect_count = sum(
            status in {"published", "delivered", "filled"}
            for status in (gray_status, alert_status, book_status)
        )
        inferred_summary = {
            "claim_count": inferred_effect_count,
            "receipt_count": inferred_effect_count,
            "uncertain_effect_count": 0,
        }
        supplied_summary = result.get("claim_receipt_summary")
        summary = (
            inferred_summary
            if supplied_summary is None
            else dict(supplied_summary)
        )
        if summary != inferred_summary:
            raise DailyError(
                "mailbox source terminal claim summary does not match receipts"
            )

        return WriterProgress.terminal(
            item_identity=handoff_id,
            stage="mailbox_ack",
            content_terminal=content_status,
            gray_report_terminal=gray_status,
            reminder_terminal=alert_status,
            book_terminal=book_status,
            knowledge_terminal=knowledge_status,
            ack_status="acked",
            new_external_effect_count=inferred_effect_count,
            claim_receipt_summary=summary,
        )

    def _repair_validation(self) -> RepairValidationService:
        return RepairValidationService(
            Path(__file__).resolve().parents[1],
            ledger=RepairValidationLedger(
                self.args.mailbox_output_dir / "repair_validation.jsonl"
            ),
        )

    def reconcile_local_mailbox(self) -> list[dict[str, str]]:
        return self._mailbox().reconcile_local()

    def publish_mailbox_handoff(
        self,
        capsule: dict[str, Any],
        *,
        object_kind: str,
        title: str,
    ) -> dict[str, Any]:
        client = self._mailbox()
        sent = client.publish_handoff(
            capsule,
            object_kind=object_kind,
            title=title,
        )
        return client.verify_local_handoff(capsule, sent)

    def _process_mailbox_message(
        self,
        message: dict[str, Any],
    ) -> dict[str, Any]:
        handoff_id = str(message.get("message_id") or "")
        capsule = message.get("payload")
        if not isinstance(capsule, dict) or capsule.get("handoff_id") != handoff_id:
            raise EnrichmentDiagnosticError(
                "mailbox message is not bound to its handoff capsule",
                category="contract_error",
                code="mailbox_message_binding_invalid",
                stage="mailbox_validation",
            )
        if capsule.get("content_transport") == "public_url_only":
            try:
                imported = OfficialAccountInbox(
                    self.args.wechat_official_output_dir
                ).import_capsule(capsule)
            except EnrichmentError as exc:
                raise EnrichmentDiagnosticError(
                    "official mailbox handoff import was rejected",
                    category="contract_error",
                    code="official_handoff_import_rejected",
                    stage="mailbox_import",
                ) from exc
            if imported.get("status") not in {"accepted", "already_present"}:
                raise EnrichmentDiagnosticError(
                    "official mailbox handoff import is not durable",
                    category="contract_error",
                    code="official_handoff_import_not_durable",
                    stage="mailbox_import",
                )
            try:
                result = _classified_source(
                    "wechat_official_accounts",
                    lambda: self.wechat_official(handoff_id=handoff_id),
                )()
            except UserActionBlocker as exc:
                waiting_items = exc.waiting_items or [{
                    "identity": handoff_id,
                    "stage": "wechat_official_validation",
                    "user_action_required": True,
                    "action": exc.action,
                    "blocker_identity": exc.blocker_key,
                    "dedup_key": exc.blocker_key,
                }]
                return {
                    "status": "waiting",
                    "business_complete": False,
                    "user_action_required": True,
                    "waiting_count": len(waiting_items),
                    "waiting_items": waiting_items,
                    "claim_receipt_summary": (
                        exc.claim_receipt_summary
                        or {
                            "claim_count": 0,
                            "receipt_count": 0,
                            "uncertain_effect_count": 0,
                        }
                    ),
                }
        elif (
            capsule.get("source_mode") == "cloud_handoff"
            or (
                isinstance(capsule.get("netdisk_job_snapshot"), dict)
                and capsule["netdisk_job_snapshot"].get("source_mode")
                == "cloud_handoff"
            )
        ):
            try:
                XiaocaoLiveService(
                    self.args.xiaocao_output_dir,
                    decision_output=self.args.decision_output_dir,
                ).import_handoff_capsule(capsule)
            except EnrichmentError as exc:
                raise EnrichmentDiagnosticError(
                    "Xiaocao mailbox handoff import was rejected",
                    category="contract_error",
                    code="xiaocao_handoff_import_rejected",
                    stage="mailbox_import",
                ) from exc
            result = _classified_source(
                "xiaocao_wechat_live",
                lambda: self.xiaocao(handoff_id=handoff_id),
            )()
        else:
            raise EnrichmentDiagnosticError(
                "mailbox handoff capsule type is unsupported",
                category="contract_error",
                code="mailbox_capsule_route_unsupported",
                stage="mailbox_routing",
            )
        completed = {
            str(value) for value in result.get("completed_handoff_ids", [])
        }
        response = {
            **result,
            "business_complete": handoff_id in completed,
        }
        if (result.get("writer_progress") or {}).get("status") == "structured_input":
            response["writer_progress"] = WriterProgress.from_dict({
                **result["writer_progress"],
                "item_identity": handoff_id,
            }).to_dict()
        if handoff_id in completed and (
            isinstance(result.get("writer_progress"), dict)
            or isinstance(result.get("events"), list)
        ):
            response["writer_progress"] = self._mailbox_terminal_progress(
                handoff_id,
                result,
            ).to_dict()
        return response

    def mailbox(self) -> dict[str, Any]:
        return RemoteMailboxDrain(
            self._mailbox(),
            processor=self._process_mailbox_message,
            failure_revision=_writer_failure_revision(),
        ).run()

    def resume_mailbox(
        self,
        message_id: str,
        *,
        repair_revision: str | None = None,
    ) -> dict[str, Any]:
        mailbox = self._mailbox()
        context = mailbox.ledger.repair_resume_context(message_id)
        validation = self._repair_validation()
        resolved_revision = repair_revision or validation.resolve_head()
        repair_authorizer = None
        if context.get("category") != "provider_wait":
            validation.require_current(
                context,
                repair_revision=resolved_revision,
            )
            repair_authorizer = (
                lambda claim, revision: validation.require_current(
                    claim,
                    repair_revision=revision,
                )
            )
        return RemoteMailboxDrain(
            mailbox,
            processor=self._process_mailbox_message,
            failure_revision=resolved_revision,
            repair_authorizer=repair_authorizer,
        ).run(
            only_message_id=message_id,
            repair_revision=resolved_revision,
        )

    def validate_repair(
        self,
        message_id: str,
        *,
        repair_revision: str | None = None,
    ) -> dict[str, Any]:
        mailbox = self._mailbox()
        context = mailbox.ledger.repair_resume_context(message_id)
        receipt = self._repair_validation().validate(
            context,
            repair_revision=repair_revision,
        )
        return receipt.to_dict()

    def _lv_service_for_sweep(self) -> LvSubscriptionService:
        if self._lv_service is None:
            self._lv_service = LvSubscriptionService.from_config(
                self.args.lv_output_dir,
                config_path=self.args.config,
            )
        return self._lv_service

    def _lv_listing_for_sweep(self) -> dict[str, Any]:
        if self._lv_listing is not None:
            return self._lv_listing
        if self._lv_listing_error is not None:
            raise self._lv_listing_error
        service = self._lv_service_for_sweep()
        try:
            self._lv_listing = service._read_opencli_listing(
                session=self.args.lv_session,
                profile=self.args.opencli_profile,
            )
        except EnrichmentError as exc:
            self._lv_listing_error = exc
            raise
        return self._lv_listing

    def _lv_unique_persisted_bundle_identity(self) -> str | None:
        """Find one pending Lv item whose semantic bundle is already durable.

        A source-level repair has no item identity of its own. If the failed
        sweep left exactly one pending item with a bound analysis request and
        validated bundle, that item is the only safe narrow continuation and
        can be resumed without reopening the provider listing. Ambiguous or
        incomplete local state deliberately falls back to the source-level
        path, which preserves the existing fail-closed behavior.
        """

        service = self._lv_service_for_sweep()
        output_dir = Path(self.args.lv_output_dir).expanduser().resolve()
        candidates: list[str] = []
        for row in service.pending_items():
            identity = str(row.get("identity") or "").strip()
            version_key = str(row.get("version_key") or "").strip()
            if not identity or not version_key:
                continue
            artifact_dir = output_dir / "artifacts" / version_key
            request_path = artifact_dir / "analysis_request.json"
            try:
                request = json.loads(request_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(request, dict):
                continue
            if (
                str(request.get("identity") or "") != identity
                or str(request.get("version_key") or "") != version_key
            ):
                continue
            if _persisted_validated_bundle({
                "artifact_dir": str(artifact_dir),
            }) is not None:
                candidates.append(identity)
        return candidates[0] if len(candidates) == 1 else None

    def _complete_lv_video_transcripts(self) -> list[dict[str, Any]]:
        manifest_path = self.args.video_output_dir / "manifest.json"
        if not manifest_path.is_file():
            return []
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        completed = []
        for item in (manifest.get("items") or {}).values():
            if (
                not isinstance(item, dict)
                or item.get("author") != "吕晓彤"
                or item.get("media_type") != "video"
                or item.get("present") is not True
            ):
                continue
            events_path = (
                self.args.video_output_dir
                / "enrichment"
                / str(item.get("version_key") or "")
                / "events.jsonl"
            )
            if not events_path.is_file():
                continue
            try:
                states = [
                    json.loads(line)
                    for line in events_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            except (OSError, json.JSONDecodeError):
                continue
            state = next(
                (
                    row
                    for row in reversed(states)
                    if row.get("status") in {"verified", "decided"}
                    and row.get("transcript_path")
                    and row.get("transcript_sha256")
                ),
                None,
            )
            if not isinstance(state, dict):
                continue
            transcript_path = Path(str(state["transcript_path"])).expanduser()
            if not transcript_path.is_absolute():
                transcript_path = transcript_path.resolve()
            transcript_sha256 = str(state["transcript_sha256"])
            if (
                not transcript_path.is_file()
                or not re.fullmatch(r"[0-9a-f]{64}", transcript_sha256)
                or hashlib.sha256(transcript_path.read_bytes()).hexdigest()
                != transcript_sha256
            ):
                continue
            completed.append(
                {
                    key: item[key]
                    for key in (
                        "identity",
                        "version_key",
                        "provider_identity_sha256",
                        "path",
                        "name",
                        "size",
                        "modified_at",
                    )
                }
                | {
                    "transcript_complete": True,
                    "transcript_path": str(transcript_path.resolve()),
                    "transcript_sha256": transcript_sha256,
                }
            )
        return completed

    def _pipeline(
        self,
        context: DailyPublicationContext,
    ) -> DailyPublicationPipeline:
        lianghui = self._lianghui_client()
        delegate = DecisionPipeline(
            self.args.decision_output_dir,
            household_context_loader=functools.partial(
                _load_household_context_with_retry,
                lianghui,
            ),
        )
        return DailyPublicationPipeline(
            delegate,
            ledger=self.publications,
            client=lianghui,
            context=context,
            # The validated semantic bundle already publishes LiangHui
            # viewpoints/evaluations/relations atomically. Trading consumers
            # compose a compact projection from those records; production no
            # longer pauses each object for a second source-notes handoff.
            source_preparation=None,
        )

    def prepare_trading_sources(self, state: dict) -> dict:
        from xiaocao.kol.trading_context import build_trading_context, summarize_context
        from xiaocao.kol.trading_source_handoff import complete_source_handoff

        try:
            return complete_source_handoff(
                self.trading_source_root(), state, build_context=build_trading_context,
                summarize_context=summarize_context, read_response=_read_agent_json,
            )
        except ValueError as exc:
            raise DailyError(str(exc)) from exc

    def prepare_pending_trading_sources(self) -> None:
        from xiaocao.kol.trading_source_handoff import pending_source_handoffs

        root = self.trading_source_root()
        for key in pending_source_handoffs(root):
            self.prepare_trading_sources(self.publications.status(key))

    def trading_source_root(self) -> Path:
        return Path(getattr(self.args, "trading_root", self.args.output_dir / "source-context")).resolve()

    @staticmethod
    def _terminal(result_path: Path | str) -> dict[str, Any]:
        value = json.loads(Path(result_path).read_text(encoding="utf-8"))
        try:
            terminal = value["items"][0]["daily_terminal"]
        except (KeyError, IndexError, TypeError) as exc:
            raise DailyError("source result lacks a Ticket 07 terminal") from exc
        if not isinstance(terminal, dict):
            raise DailyError("source Ticket 07 terminal is invalid")
        return terminal

    @staticmethod
    def _metadata_companion_suppression_is_safe(
        row: dict[str, Any],
    ) -> bool:
        """Allow companion suppression only before acquisition begins."""
        return (
            row.get("media_type") == "pdf"
            and row.get("stage") == "discovered"
        )

    def lv(
        self,
        *,
        only_identity: str | None = None,
        refresh_listing: bool = True,
    ) -> dict[str, Any]:
        service = self._lv_service_for_sweep()
        if refresh_listing:
            listing = self._lv_listing_for_sweep()
            service.poll_opencli(
                session=self.args.lv_session,
                profile=self.args.opencli_profile,
                listing=listing,
            )
        migration_handler = getattr(
            service,
            "retire_packaged_historical_backlog",
            None,
        )
        eligibility_migration = (
            migration_handler() if callable(migration_handler) else None
        )
        if (
            eligibility_migration is not None
            and eligibility_migration.get("status") == "blocked"
        ):
            raise DailyError(
                "Lv historical eligibility migration did not pass its CAS gate"
            )
        pending = service.pending_items()
        if only_identity is not None and not any(
            str(row.get("identity") or "") == only_identity for row in pending
        ):
            retired = (
                service.status().get("items", {}).get(only_identity)
            )
            if (
                isinstance(retired, dict)
                and retired.get("pause_reason")
                == "historical_backlog_retired"
            ):
                return {
                    "status": "no_update",
                    "historical_retirement": {
                        "identity": only_identity,
                        "version_key": str(retired.get("version_key") or ""),
                        "pause_reason": "historical_backlog_retired",
                    },
                }
        pending.sort(
            key=lambda row: (
                -int(row.get("modified_at") or 0),
                str(row.get("path") or ""),
                str(row.get("identity") or ""),
            )
        )
        pending = _one_exact_pending(
            pending,
            only_identity,
            label="lv narrow repair",
        )
        complete_video_transcripts = self._complete_lv_video_transcripts()
        for row in pending:
            if not self._metadata_companion_suppression_is_safe(row):
                continue
            proof = service.metadata_companion_proof(
                str(row["identity"]),
                complete_video_transcripts=complete_video_transcripts,
            )
            if proof is not None:
                service.record_metadata_companion_suppression(
                    str(row["identity"]),
                    proof=proof,
                )
        pending = service.pending_items()
        pending.sort(
            key=lambda row: (
                -int(row.get("modified_at") or 0),
                str(row.get("path") or ""),
                str(row.get("identity") or ""),
            )
        )
        pending = _one_exact_pending(
            pending,
            only_identity,
            label="lv narrow repair",
        )
        if not pending:
            return {"status": "no_update"}
        events = []
        waiting = 0
        waiting_items = []
        suppressed = 0
        claim_receipt_summary = {
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        }
        for row in pending:
            identity = str(row["identity"])
            try:
                service.download_opencli(
                    identity,
                    session=self.args.lv_session,
                    profile=self.args.opencli_profile,
                )
            except EnrichmentError as exc:
                failure, retryable = _isolated_item_failure(
                    exc,
                    default_stage="small_item_processing",
                )
                failure_audit = service.record_item_failure(
                    identity,
                    failure=failure,
                    retryable=retryable,
                )
                item_summary = _claim_summary_from_failure_audit(
                    failure_audit or {}
                )
                for key in claim_receipt_summary:
                    claim_receipt_summary[key] += item_summary[key]
                waiting += 1
                waiting_item = {
                    "identity": identity,
                    "version_key": str(row.get("version_key") or ""),
                    "name": str(row.get("name") or ""),
                    "stage": failure["stage"],
                    "failure": {**failure, "retryable": retryable},
                }
                waiting_items.append(waiting_item)
                if failure["code"] in {
                    "blocked_download_frame_missing",
                    "provider_download_filtered",
                }:
                    affected = [
                        candidate
                        for candidate in pending
                        if candidate.get("media_type") == row.get("media_type")
                    ]
                    progress = _source_failure_repair_progress(
                        adapter="lv_text_image",
                        item=row,
                        affected_items=affected,
                        failure=failure,
                        failure_audit=failure_audit,
                        provider_contract_version=(
                            BLOCKED_DOWNLOAD_PROVIDER_CONTRACT_VERSION
                        ),
                        targeted_test_profile="kol_lv_download_recovery",
                        retryability=(
                            "retryable" if retryable else "not_retryable"
                        ),
                    )
                    return {
                        "status": "waiting",
                        "waiting_count": waiting,
                        "waiting_items": waiting_items,
                        "suppressed_companion_count": suppressed,
                        "resume_policy": progress.next_action,
                        "repair_key": progress.failure_fingerprint,
                        "repair_required": True,
                        "user_action_required": False,
                        "writer_progress": progress.to_dict(),
                        "claim_receipt_summary": (
                            progress.details["claim_receipt_summary"]
                        ),
                    }
                continue
            ingest = service.ingest_browser_download(identity)
            request = service.prepare_analysis_request(ingest)
            semantic_request = {
                **request,
                "event": "daily_analysis_input_required",
                "adapter": "lv_text_image",
                "analysis_request_path": request["request_path"],
                "required_content_value": (
                    "low_density|promoted(report_only|alert_eligible)"
                ),
            }
            bundle_path = _persisted_validated_bundle(semantic_request)
            primary_progress = None
            if bundle_path is not None and ingest["media_type"] == "pdf":
                primary_progress = _lv_pdf_dependency_progress(
                    request, bundle_path, self.args.video_output_dir,
                    complete_video_transcripts,
                )
                if primary_progress and primary_progress["requires_relationship_review"]:
                    semantic_request["primary_source_readback"] = primary_progress
                    semantic_request["required_relationship_action"] = (
                        "Reassess only the pending relationship against this exact "
                        "primary readback; preserve source claims and evidence. "
                        "Use the evidence-limited PDF fallback when the primary is "
                        "unavailable; never claim the full video was reviewed."
                    )
                    bundle_path = None
            reused_bundle = bundle_path is not None
            if bundle_path is None:
                try:
                    bundle_path = _read_agent_path(
                        semantic_request,
                        "bundle_path",
                    )
                except SemanticInputUnavailable as exc:
                    if not exc.request:
                        raise
                    waiting += 1
                    waiting_items.append(_semantic_waiting_item(
                        exc.request,
                        identity=identity,
                        version_key=str(row.get("version_key") or ""),
                        name=str(row.get("name") or ""),
                        author=str(row.get("author") or "吕晓彤"),
                    ))
                    # stdin EOF closes the semantic channel for this sweep. Do not
                    # acquire more pending items that cannot receive a bundle.
                    break
            bundle_path = _require_canonical_semantic_artifact(
                bundle_path,
                semantic_request,
            )
            if reused_bundle:
                _record_structured_input_consumption(
                    semantic_request,
                    field="bundle_path",
                    path=bundle_path,
                )
            if ingest["media_type"] == "pdf":
                relationship = service.record_pdf_relationship(
                    identity,
                    bundle_path=bundle_path,
                    complete_video_transcripts=complete_video_transcripts,
                )
                if relationship["route"] == "companion_suppressed":
                    events.append(
                        _lv_suppressed_companion_terminal(relationship)
                    )
                    suppressed += 1
                    continue
                if relationship["route"] == "waiting_primary_source":
                    primary_progress = _lv_pdf_dependency_progress(
                        request, bundle_path, self.args.video_output_dir,
                        complete_video_transcripts,
                    )
                    if not primary_progress or primary_progress["requires_relationship_review"]:
                        raise DailyError("PDF relationship still pending after primary state changed")
                    waiting += 1
                    waiting_items.append({
                        "identity": identity,
                        "version_key": str(row.get("version_key") or ""),
                        "name": str(row.get("name") or ""),
                        "stage": "waiting_primary_source",
                        "category": "provider_wait",
                        "code": "primary_source_pending",
                        "failure": {
                            "category": "provider_wait",
                            "code": "primary_source_pending",
                            "stage": "waiting_primary_source",
                            "retryable": True,
                        },
                        "next_poll_not_before": (
                            primary_progress["next_poll_not_before"]
                        ),
                        "primary_source_readback": primary_progress,
                        "source_acquisition": "completed",
                        "status_explanation": "PDF已取得；待主来源回执核对，不是等待PDF下载",
                        "related_source_part": relationship.get(
                            "related_source_part"
                        ),
                    })
                    continue
            context = _lv_publication_context(ingest, bundle_path)
            state = service.decide(
                identity,
                bundle_path=bundle_path,
                decision_output_dir=self.args.decision_output_dir,
                sender=_sender,
                pipeline=self._pipeline(context),
            )
            events.append(self._terminal(state["decision_result_path"]))
        if events:
            return {
                "status": "completed",
                "events": events,
                "waiting_count": waiting,
                "waiting_items": waiting_items,
                "suppressed_companion_count": suppressed,
                "claim_receipt_summary": claim_receipt_summary,
            }
        if waiting:
            return {
                "status": "waiting",
                "waiting_count": waiting,
                "waiting_items": waiting_items,
                "suppressed_companion_count": suppressed,
                "claim_receipt_summary": claim_receipt_summary,
            }
        return {
            "status": "no_update",
            "suppressed_companion_count": suppressed,
        }

    def lv_narrow_resume(self, surface: str) -> dict[str, Any]:
        identity = _exact_progress_surface("lv_text_image", surface)
        if identity == "source":
            persisted_identity = self._lv_unique_persisted_bundle_identity()
            if persisted_identity is not None:
                return self.lv(
                    only_identity=persisted_identity,
                    refresh_listing=False,
                )
            return self.lv()
        return self.lv(only_identity=identity, refresh_listing=False)

    def lv_household_recovery_target(self) -> dict[str, str]:
        """Bind recovery to one canonical bundle without source discovery."""
        identity = self._lv_unique_persisted_bundle_identity()
        if identity is None:
            raise DailyError("household recovery requires a unique retained bundle")
        rows = _one_exact_pending(
            self._lv_service_for_sweep().pending_items(), identity, label="household recovery",
        )
        if len(rows) != 1:
            raise DailyError("household recovery retained identity is not pending")
        base = Path(self.args.lv_output_dir).expanduser().resolve() / "artifacts" / rows[0]["version_key"]
        request_path = base / "analysis_request.json"
        bundle = _require_canonical_semantic_artifact(
            base / "validated_bundle.json", {"analysis_request_path": str(request_path)},
        )
        return {
            "source_identity": identity,
            "bundle_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
        }

    def lv_filtered_image_reconcile(self, surface: str) -> dict[str, Any]:
        identity = _exact_progress_surface("lv_text_image", surface)
        if identity == "source":
            raise DailyError(
                "filtered image preview requires one exact item identity"
            )
        service = self._lv_service_for_sweep()
        item = service.status().get("items", {}).get(identity)
        if not isinstance(item, dict):
            raise DailyError("filtered image preview identity is unknown")
        listing = service._read_opencli_listing(
            session=self.args.lv_session,
            profile=self.args.opencli_profile,
            exact_path=str(item.get("path") or ""),
        )
        service.poll_opencli(
            session=self.args.lv_session,
            profile=self.args.opencli_profile,
            listing=listing,
        )
        service.reconcile_filtered_image_preview(
            identity,
            session=self.args.lv_session,
            profile=self.args.opencli_profile,
            listing=listing,
        )
        return self.lv(only_identity=identity, refresh_listing=False)

    def lv_reconcile(self, progress: WriterProgress) -> dict[str, Any]:
        raise DailyError(
            f"Lv has no authoritative {progress.details['readback_operation']}"
        )

    def lv_terminal_reconcile(
        self,
        progress: WriterProgress,
    ) -> dict[str, Any]:
        if (
            progress.details["effect_kind"] != "source_terminal"
            or progress.details["readback_operation"]
            != "read_lv_text_image_terminal_receipts"
        ):
            raise DailyError("Lv terminal readback operation is unsupported")
        decision = _lv_text_image_terminal_decision(
            self,
            progress.item_identity,
        )
        terminal = decision["terminal"]
        report = terminal.get("gray_report") or {}
        publication_receipt_id = ""
        if report.get("status") == "published":
            publication_key = publication_id_for_source(
                adapter="lv_text_image",
                source_identity=progress.item_identity,
            )
            publication = self.publications.status(publication_key)
            receipt = publication.get("publish_receipt") or {}
            if (
                publication.get("completed") is not True
                or receipt.get("detailUrl") != report.get("detail_url")
            ):
                raise DailyError("Lv terminal publication receipt changed")
            publication_receipt_id = str(
                receipt.get("idempotencyKey")
                or receipt.get("receiptId")
                or ""
            )
        outcome = {
            "status": "no_update",
            "terminal_event": terminal,
            "authoritative_readback": {
                "decision_result_sha256": decision["result_sha256"],
                "publication_receipt_id": publication_receipt_id,
                "book_terminal": str(
                    (terminal.get("book_kol_us") or {}).get("status") or ""
                ),
                "knowledge_terminal": str(
                    (terminal.get("knowledge_effect") or {}).get("status")
                    or ""
                ),
                "external_business_effects_replayed": False,
            },
        }
        return _reconciliation_result(progress, outcome)

    def lv_structured_input(self, progress: WriterProgress) -> dict[str, Any]:
        return _consume_structured_input(
            progress,
            lambda: self.lv(
                only_identity=progress.item_identity,
                refresh_listing=False,
            ),
        )

    def videos(
        self,
        *,
        only_identity: str | None = None,
        refresh_listing: bool = True,
        observability_repair_revision: str | None = None,
    ) -> dict[str, Any]:
        service = SubscriptionVideoService(
            self.args.video_output_dir,
            config_path=self.args.config,
        )
        if refresh_listing:
            service.scan_opencli(
                lv_session=self.args.lv_session,
                private_session=self.args.private_session,
                profile=self.args.opencli_profile,
                lv_listing=self._lv_listing_for_sweep(),
            )
        pending = service.pending_items()
        pending = _one_exact_pending(
            pending,
            only_identity,
            label="video progress",
        )
        if not pending:
            return {"status": "no_update"}
        pending.sort(
            key=lambda row: (
                0 if row.get("source") == LV_SOURCE else 1,
                -int(
                    row.get("remote_activity_at")
                    or row.get("modified_at")
                    or 0
                ),
                str(row.get("path") or ""),
            )
        )
        events = []
        waiting = 0
        waiting_items = []
        pending_transfer_claims: dict[str, bool] = {}
        for item in pending:
            state = _persisted_video_analysis_request(
                self.args.video_output_dir,
                item,
            )
            try:
                if state is None:
                    state = service.advance_item(
                        item,
                        lv_session=self.args.lv_session,
                        private_session=self.args.private_session,
                        enrichment_session=self.args.enrichment_session,
                        profile=self.args.opencli_profile,
                        observability_repair_revision=(
                            observability_repair_revision
                        ),
                    )
            except EnrichmentError as exc:
                if str(exc) == (
                    "Lv cloud transfer did not materialize after bounded "
                    "exact reconciliation"
                ):
                    raise _lv_transfer_user_action_blocker(
                        self.args.video_output_dir,
                        pending,
                        item,
                        blocker_key="lv-cloud-transfer-not-materialized",
                        action=(
                            "转存点击已达到本对象的重试边界，但尚无成功回执，目标目录和"
                            "全局精确搜索均未找到文件。这不是已确认转存，也不代表百度权限"
                            "不足；外部结果仍不确定，保留账本并停止追加点击，只读对账。"
                        ),
                    ) from exc
                if str(exc) == "Lv cloud transfer was rejected by provider":
                    raise _lv_transfer_user_action_blocker(
                        self.args.video_output_dir,
                        pending,
                        item,
                        blocker_key="lv-cloud-transfer-provider-rejected",
                        action=(
                            "百度网盘明确拒绝了吕晓彤视频转存。请检查网盘容量、会员"
                            "文件大小或转存上限；这是提供方明确拒绝，代理不会绕过拒绝"
                            "重试或要求用户代做。处理后由代理只读对账。"
                        ),
                    ) from exc
                failure, retryable = _isolated_item_failure(
                    exc,
                    default_stage="source_acquisition",
                )
                reconciliation_binding: dict[str, str] = {}
                if "uncertain" in str(exc).casefold():
                    failure = {
                        "category": "uncertain_state",
                        "code": "transfer_receipt_reconciliation_required",
                        "stage": "cloud_transfer_reconciliation",
                    }
                    retryable = False
                    reconciliation_binding = _lv_transfer_claim_binding(
                        self.args.video_output_dir,
                        item,
                    )
                failure_audit = service.record_item_failure(
                    item,
                    failure=failure,
                    retryable=retryable,
                )
                waiting += 1
                waiting_item = {
                    "identity": str(item.get("identity") or ""),
                    "version_key": str(item.get("version_key") or ""),
                    "name": str(item.get("name") or ""),
                    "stage": failure["stage"],
                    "failure": {**failure, "retryable": retryable},
                    **reconciliation_binding,
                }
                waiting_items.append(waiting_item)
                if _requires_bounded_source_repair(failure):
                    affected = [
                        candidate
                        for candidate in pending
                        if candidate.get("source") == item.get("source")
                        and candidate.get("media_type") == item.get("media_type")
                    ]
                    progress = _source_failure_repair_progress(
                        adapter="subscription_video",
                        item=item,
                        affected_items=affected,
                        failure=failure,
                        failure_audit=(
                            failure_audit
                            if isinstance(failure_audit, dict)
                            else None
                        ),
                        provider_contract_version="subscription_video_source_v1",
                        targeted_test_profile="kol_subscription_video_source_run",
                    )
                    return {
                        "status": "waiting",
                        "waiting_count": waiting,
                        "waiting_items": waiting_items,
                        "resume_policy": progress.next_action,
                        "repair_key": progress.failure_fingerprint,
                        "repair_required": True,
                        "user_action_required": False,
                        "writer_progress": progress.to_dict(),
                    }
                continue
            if state.get("event") != "subscription_video_analysis_input_required":
                waiting += 1
                state_status = str(state.get("status") or "waiting")
                state_stage = str(
                    state.get("stage") or "cloud_enrichment"
                )
                waiting_item = {
                    key: value
                    for key, value in {
                        "identity": str(item.get("identity") or ""),
                        "version_key": str(item.get("version_key") or ""),
                        "name": str(item.get("name") or ""),
                        "author": str(item.get("author") or ""),
                        "status": state_status,
                        "stage": state_stage,
                        "trigger_attempt": state.get("trigger_attempt"),
                        "trigger_attempt_maximum": state.get(
                            "trigger_attempt_maximum"
                        ),
                        "next_poll_not_before": state.get(
                            "next_poll_not_before"
                        ),
                        "reconciliation_status": state.get(
                            "reconciliation_status"
                        ),
                        "failure_reason": state.get("failure_reason"),
                    }.items()
                    if value not in (None, "")
                }
                if waiting_item.get("next_poll_not_before"):
                    failure_code = (
                        "transcript_pending"
                        if state_status
                        in {"transcript_claimed", "transcript_requested"}
                        else state_status
                    )
                    waiting_item["category"] = "provider_wait"
                    waiting_item["code"] = failure_code
                    waiting_item["failure"] = {
                        "category": "provider_wait",
                        "code": failure_code,
                        "stage": state_stage,
                        "retryable": True,
                    }
                waiting_items.append(waiting_item)
                if state_stage == "cloud_transfer_confirmation" and state.get("claim_id"):
                    claim_id = str(state["claim_id"])
                    binding = _lv_transfer_claim_binding(
                        self.args.video_output_dir, item,
                    )
                    if binding.get("claim_identity") != (
                        f"lv_transfer:{item['version_key']}:{claim_id}"
                    ):
                        raise DailyError("Lv transfer wait claim binding changed")
                    waiting_item.update(binding)
                    pending_transfer_claims[claim_id] = (
                        pending_transfer_claims.get(claim_id, False)
                        or state.get("side_effect_uncertain") is True
                    )
                continue
            semantic_request = {
                    **state,
                    "adapter": "subscription_video",
                    "required_content_value": (
                        "low_density|promoted(report_only|alert_eligible)"
                    ),
                }
            bundle_path = _persisted_validated_bundle(semantic_request)
            reused_bundle = bundle_path is not None
            if bundle_path is None:
                try:
                    bundle_path = _read_agent_path(
                        semantic_request,
                        "bundle_path",
                    )
                except SemanticInputUnavailable as exc:
                    if not exc.request:
                        raise
                    waiting += 1
                    waiting_items.append(_semantic_waiting_item(
                        exc.request,
                        identity=str(item.get("identity") or ""),
                        version_key=str(item.get("version_key") or ""),
                        name=str(item.get("name") or ""),
                        author=str(item.get("author") or ""),
                    ))
                    # A TTY can report EOF for only the current read. Treat it as
                    # closing the channel for the whole adapter sweep so historical
                    # backlog cannot trigger more acquisition work.
                    break
            bundle_path = _require_canonical_semantic_artifact(
                bundle_path,
                semantic_request,
            )
            if reused_bundle:
                _record_structured_input_consumption(
                    semantic_request,
                    field="bundle_path",
                    path=bundle_path,
                )
            context = _video_publication_context(item, state)
            decision = service.decide_item(
                item,
                bundle_path=bundle_path,
                decision_output_dir=self.args.decision_output_dir,
                sender=_sender,
                pipeline=self._pipeline(context),
            )
            events.append(self._terminal(decision["decision_result_path"]))
        if events:
            return {
                "status": "completed",
                "events": events,
                "waiting_count": waiting,
                "waiting_items": waiting_items,
            }
        return {
            "status": "waiting",
            "waiting_count": waiting,
            "waiting_items": waiting_items,
            **({"claim_receipt_summary": {
                "claim_count": len(pending_transfer_claims),
                "receipt_count": 0,
                "uncertain_effect_count": sum(pending_transfer_claims.values()),
            }} if pending_transfer_claims else {}),
        }

    def videos_reconcile(self, progress: WriterProgress) -> dict[str, Any]:
        service = SubscriptionVideoService(
            self.args.video_output_dir,
            config_path=self.args.config,
        )
        exact = [
            row
            for row in service.pending_items()
            if str(row.get("identity") or "") == progress.item_identity
        ]
        if len(exact) > 1:
            raise DailyError("video readback found duplicate exact pending items")
        if (
            progress.details["effect_kind"] != "cloud_transfer"
            or progress.details["readback_operation"]
            != "read_lv_transfer_claim_receipt"
            or not str(progress.details["claim_identity"]).startswith(
                "lv_transfer:"
            )
        ):
            raise DailyError("video readback operation is unsupported")
        if not exact:
            raise DailyError("video readback lost its exact pending item")
        binding = _lv_transfer_claim_binding(
            self.args.video_output_dir,
            exact[0],
        )
        if binding.get("claim_identity") != progress.details["claim_identity"]:
            raise DailyError("video readback claim identity changed")
        version = str(exact[0].get("version_key") or "")
        claim_path = (
            self.args.video_output_dir
            / "claims"
            / f"lv_transfer_{version}.json"
        )
        try:
            claim_before = json.loads(claim_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DailyError("video readback claim is invalid") from exc
        legacy_observability_gap = (
            claim_before.get("status") == "blocked"
            and claim_before.get("blocker_key")
            == "lv-cloud-transfer-not-materialized"
            and claim_before.get("provider_outcome") == "unobserved"
            and "provider_request_observed" not in claim_before
            and "provider_response_observed" not in claim_before
        )
        service.transfer_lv_video(
            exact[0],
            lv_session=self.args.lv_session,
            private_session=self.args.private_session,
            profile=self.args.opencli_profile,
            readback_only=True,
        )
        receipt_path = (
            self.args.video_output_dir
            / "receipts"
            / f"lv_transfer_{version}.json"
        )
        resolved = receipt_path.is_file()
        readback = {
            "claim_identity": progress.details["claim_identity"],
            "receipt_sha256": (
                hashlib.sha256(receipt_path.read_bytes()).hexdigest()
                if resolved
                else None
            ),
            "effect_observed": "completed" if resolved else "absent",
        }
        if resolved:
            outcome = {
                "status": "no_update",
                "authoritative_readback": readback,
            }
        elif legacy_observability_gap:
            outcome = {
                "status": "waiting",
                "waiting_count": 1,
                "waiting_items": [{
                    "identity": progress.item_identity,
                    "version_key": version,
                    "stage": "cloud_transfer_confirmation",
                    "failure": {
                        "category": "provider_contract_error",
                        "code": "lv_transfer_response_unobserved_legacy",
                        "stage": "cloud_transfer_confirmation",
                        "retryable": True,
                    },
                }],
                "failure": {
                    "category": "provider_contract_error",
                    "code": "lv_transfer_response_unobserved_legacy",
                    "stage": "cloud_transfer_confirmation",
                    "retryable": True,
                },
                "authoritative_readback": readback,
            }
        else:
            readback_evidence_sha256 = hashlib.sha256(
                _canonical(readback).encode("utf-8")
            ).hexdigest()
            claim_id = str(progress.details["claim_identity"]).rsplit(
                ":", 1
            )[-1]
            reconciled_claim = service.record_lv_transfer_absence_reconciliation(
                exact[0],
                claim_id=claim_id,
                readback_evidence_sha256=readback_evidence_sha256,
            )
            if reconciled_claim.get("status") == "blocked":
                blocked, summary = _lv_transfer_blocked_item_projection(
                    self.args.video_output_dir, exact,
                )
                action = (
                    "本对象两次自动转存预算已耗尽，私有目录与精确搜索仍无副本，"
                    "提供方结果未观测；保留原声明，等待可核验的外部结果或本对象"
                    "单次恢复授权，代理不得自动追加点击。"
                )
                following = WriterProgress.user_action_required(
                    item_identity=progress.item_identity,
                    stage="cloud_transfer_confirmation", action=action,
                    blocker_identity="lv-cloud-transfer-not-materialized",
                    dedup_key=f"lv-cloud-transfer-not-materialized:{progress.item_identity}",
                    claim_receipt_summary=summary,
                )
                return _reconciliation_result(progress, {
                    "status": "waiting", "waiting_count": 1,
                    "waiting_items": blocked,
                    "writer_progress": following.to_dict(),
                    "authoritative_readback": readback,
                })
            outcome = {
                "status": "waiting",
                "waiting_count": 1,
                "waiting_items": [{
                    "identity": progress.item_identity,
                    "version_key": version,
                    "stage": "source_run",
                    "failure": {
                        "category": "internal_state_error",
                        "code": (
                            "cloud_transfer_unobserved_reconciled_absent"
                        ),
                        "stage": "source_run",
                        "retryable": False,
                    },
                }],
                "authoritative_readback": readback,
            }
        return _reconciliation_result(
            progress,
            outcome,
        )

    def videos_blocked_reconciliation_progress(
        self,
        identity: str,
    ) -> WriterProgress:
        service = SubscriptionVideoService(
            self.args.video_output_dir,
            config_path=self.args.config,
        )
        exact = _one_exact_pending(
            service.pending_items(),
            identity,
            label="blocked video readback",
        )
        item = exact[0]
        binding = _lv_transfer_claim_binding(
            self.args.video_output_dir,
            item,
        )
        if set(binding) != {
            "effect_kind",
            "claim_identity",
            "readback_operation",
        }:
            raise DailyError("blocked video readback lost its claim binding")
        version = str(item.get("version_key") or "")
        claim_path = (
            self.args.video_output_dir
            / "claims"
            / f"lv_transfer_{version}.json"
        )
        try:
            claim = json.loads(claim_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DailyError("blocked video readback claim is invalid") from exc
        if not (
            claim.get("status") == "blocked"
            and claim.get("blocker_key")
            == "lv-cloud-transfer-not-materialized"
            and claim.get("provider_outcome") == "unobserved"
            and claim.get("provider_request_observed") in (None, False)
            and claim.get("provider_response_observed") in (None, False)
        ):
            raise DailyError(
                "blocked video readback target is not an unobserved transfer"
            )
        return WriterProgress.reconcile_required(
            item_identity=identity,
            stage="cloud_transfer_reconciliation",
            effect_kind=binding["effect_kind"],
            claim_identity=binding["claim_identity"],
            readback_operation=binding["readback_operation"],
            claim_receipt_summary={
                "claim_count": 1,
                "receipt_count": 0,
                "uncertain_effect_count": 1,
            },
        )

    def videos_terminal_reconcile(
        self,
        progress: WriterProgress,
    ) -> dict[str, Any]:
        if (
            progress.details["effect_kind"] != "source_terminal"
            or progress.details["readback_operation"]
            != "read_subscription_video_terminal_receipts"
        ):
            raise DailyError("video terminal readback operation is unsupported")
        service = SubscriptionVideoService(
            self.args.video_output_dir,
            config_path=self.args.config,
        )
        manifest = service.status()
        candidates = []
        for collection_name in ("items", "episodes"):
            collection = manifest.get(collection_name)
            if isinstance(collection, dict):
                candidate = collection.get(progress.item_identity)
                if isinstance(candidate, dict):
                    candidates.append(candidate)
        if len(candidates) != 1:
            raise DailyError("video terminal readback target changed")
        item = candidates[0]
        result_path = Path(
            str(item.get("decision_result_path") or "")
        ).expanduser().resolve()
        result_sha256 = str(item.get("decision_result_sha256") or "")
        if (
            item.get("completed_version_key") != item.get("version_key")
            or not result_path.is_file()
            or not re.fullmatch(r"[0-9a-f]{64}", result_sha256)
            or hashlib.sha256(result_path.read_bytes()).hexdigest()
            != result_sha256
        ):
            raise DailyError("video terminal decision receipt is incomplete")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        try:
            terminal = dict(result["items"][0]["daily_terminal"])
        except (KeyError, IndexError, TypeError) as exc:
            raise DailyError("video terminal result lacks daily receipt") from exc
        content = dict(terminal.get("content_value") or {})
        if not str(content.get("reason") or "").strip():
            content["reason"] = str(
                content.get("no_alert_reason") or ""
            ).strip()
        terminal["content_value"] = content
        publication_key = (
            "xiaocao:subscription_video:" + progress.item_identity
        )
        publication = self.publications.status(publication_key)
        receipt = publication.get("publish_receipt") or {}
        if (
            publication.get("completed") is not True
            or receipt.get("detailUrl")
            != (terminal.get("gray_report") or {}).get("detail_url")
        ):
            raise DailyError("video terminal publication receipt changed")
        outcome = {
            "status": "no_update",
            "terminal_event": terminal,
            "authoritative_readback": {
                "decision_result_sha256": result_sha256,
                "publication_receipt_id": str(
                    receipt.get("idempotencyKey")
                    or receipt.get("receiptId")
                    or ""
                ),
                "book_terminal": str(
                    (terminal.get("book_kol_us") or {}).get("status") or ""
                ),
                "external_business_effects_replayed": False,
            },
        }
        return _reconciliation_result(progress, outcome)

    def videos_narrow_resume(self, surface: str) -> dict[str, Any]:
        identity = _exact_progress_surface("subscription_video", surface)
        if identity == "source":
            service = SubscriptionVideoService(
                self.args.video_output_dir,
                config_path=self.args.config,
            )
            retained = []
            for item in service.pending_items():
                request = _persisted_video_analysis_request(
                    self.args.video_output_dir, item,
                )
                if request is not None and _persisted_validated_bundle(request) is not None:
                    retained.append(str(item["identity"]))
                if item.get("source") != LV_SOURCE:
                    continue
                claim_path = (self.args.video_output_dir / "claims"
                              / f"lv_transfer_{item['version_key']}.json")
                if not claim_path.is_file():
                    continue
                claim = json.loads(claim_path.read_text(encoding="utf-8"))
                if not is_retryable_lv_transfer_timeout(claim):
                    continue
                if (
                    claim.get("source_identity") != item["identity"]
                    or claim.get("source_version_key") != item["version_key"]
                    or claim.get("source_size") != item.get("size")
                    or not claim.get("triggered_at")
                ):
                    raise DailyError("video timeout claim binding changed")
                retained.append(str(item["identity"]))
            retained = list(dict.fromkeys(retained))
            if len(retained) > 1:
                raise DailyError("video source resume has multiple retained bundles")
            if retained:
                return self.videos(only_identity=retained[0], refresh_listing=False)
            return self.videos()
        return self.videos(
            only_identity=identity,
            refresh_listing=False,
            observability_repair_revision=getattr(
                self.args,
                "repair_revision",
                None,
            ),
        )

    def videos_structured_input(
        self,
        progress: WriterProgress,
    ) -> dict[str, Any]:
        return _consume_structured_input(
            progress,
            lambda: self.videos(
                only_identity=progress.item_identity,
                refresh_listing=False,
            ),
        )

    @staticmethod
    def _handoff(path: Path) -> dict[str, Any]:
        if path.stat().st_size > MAX_HANDOFF_BYTES:
            raise DailyError("Xiaocao handoff exceeds the lightweight boundary")
        value = json.loads(path.read_text(encoding="utf-8"))
        expected = str(value.get("handoff_sha256") or "")
        unsigned = dict(value)
        unsigned.pop("handoff_sha256", None)
        actual = hashlib.sha256(_canonical(unsigned).encode()).hexdigest()
        if (
            expected != actual
            or value.get("large_payload_local_bytes") != 0
            or "media_path" in value
            or "video_path" in value
        ):
            raise DailyError("Xiaocao lightweight handoff is invalid")
        return value

    def xiaocao(
        self,
        handoff_id: str | None = None,
        *,
        only_identity: str | None = None,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        service = XiaocaoLiveService(
            self.args.xiaocao_output_dir,
            decision_output=self.args.decision_output_dir,
        )
        handoff_paths = sorted({
            *self.args.xiaocao_output_dir.rglob("handoffs/*.json"),
            *self.args.xiaocao_output_dir.rglob("imported_handoffs/*.json"),
        })
        handoffs: dict[str, dict[str, Any]] = {}
        for path in handoff_paths:
            handoff = self._handoff(path)
            handoff_key = str(handoff.get("handoff_id") or "") or (
                "legacy:"
                f"{handoff.get('capture_job_id')}:"
                f"{handoff.get('netdisk_job_id')}"
            )
            existing = handoffs.get(handoff_key)
            if existing is not None and existing != handoff:
                raise DailyError("conflicting Xiaocao handoff capsules")
            handoffs[handoff_key] = handoff
        ordered_handoffs = sorted(
            handoffs.values(),
            key=lambda row: str(row.get("published_at") or ""),
            reverse=True,
        )
        excluded = {str(value) for value in exclude_handoff_ids}
        if handoff_id is not None and only_identity is not None:
            raise DailyError("Xiaocao exact selectors are mutually exclusive")
        if only_identity is not None:
            ordered_handoffs = [
                row
                for row in ordered_handoffs
                if str(row.get("capture_job_id") or "") == only_identity
            ]
            if len(ordered_handoffs) != 1:
                raise DailyError(
                    "target Xiaocao capture is not one exact durable handoff"
                )
        elif handoff_id is not None:
            ordered_handoffs = [
                row
                for row in ordered_handoffs
                if row.get("handoff_id") == handoff_id
            ]
            if not ordered_handoffs:
                raise DailyError("target Xiaocao handoff is not locally durable")
        elif excluded:
            ordered_handoffs = [
                row
                for row in ordered_handoffs
                if str(row.get("handoff_id") or "") not in excluded
            ]
        events = []
        completed_handoff_ids: list[str] = []
        waiting = 0
        waiting_items: list[dict[str, Any]] = []
        for handoff_index, handoff in enumerate(ordered_handoffs):
            if handoff.get("schema_version") == 2:
                service.import_handoff_capsule(handoff)
            job_id = str(handoff["netdisk_job_id"])
            state = service.netdisk.status(job_id)
            if "source_catalogue" in handoff and state.get("status") in {"verified", "decided"}:
                # Preserve the remote archive/transcript. Its recording date is
                # not independent publication time for decisions or reminders.
                waiting += 1
                waiting_items.append({
                    "identity": str(handoff["capture_job_id"]),
                    "stage": "source_evidence",
                    "code": "recorded_publication_time_unverified",
                    "source_event_date": handoff["source_event_date"],
                })
                continue
            if state.get("status") == "decided":
                result_path = Path(str(state.get("decision_result_path") or ""))
                if result_path.is_file():
                    value = json.loads(result_path.read_text(encoding="utf-8"))
                    if (value.get("items") or [{}])[0].get("daily_terminal"):
                        if (
                            hashlib.sha256(result_path.read_bytes()).hexdigest()
                            != state.get("decision_result_sha256")
                        ):
                            raise DailyError(
                                "Xiaocao decision result changed"
                            )
                        if handoff_id is not None or only_identity is not None:
                            events.append(value["items"][0]["daily_terminal"])
                        completed_handoff_ids.append(str(handoff["handoff_id"]))
                        continue
                else:
                    # A legacy or synthetic decided receipt without a bound
                    # result cannot be upgraded automatically.
                    continue
                # Only the newest handoff may upgrade an earlier bare Ticket 03
                # decision into the Ticket 07 publication terminal. Older
                # historical decisions remain reconciliation-only.
                if handoff_index != 0:
                    continue
                bundle_path = Path(
                    str(state.get("decision_bundle_path") or "")
                ).expanduser().resolve()
                if (
                    not bundle_path.is_file()
                    or hashlib.sha256(bundle_path.read_bytes()).hexdigest()
                    != state.get("decision_bundle_sha256")
                ):
                    raise DailyError(
                        "latest Xiaocao decision bundle receipt is missing"
                    )
                context = DailyPublicationContext(
                    adapter="xiaocao_live",
                    source_identity=str(handoff["capture_job_id"]),
                    publication_version=str(state["transcript_sha256"]),
                    kol_id="kol-xiaocao",
                    source="小草直播",
                    source_published_at=source_publication_time(handoff),
                    media_types=("video",),
                    source_parts=({
                        "identity": str(handoff["capture_job_id"]),
                        "version": str(state["transcript_sha256"]),
                        "order": 1,
                        "size": 0,
                        "evidence_sha256": str(state["transcript_sha256"]),
                    },),
                )
                decided = service.netdisk.decide(
                    job_id,
                    bundle_path=bundle_path,
                    decision_output_dir=self.args.decision_output_dir,
                    sender=_sender,
                    pipeline=self._pipeline(context),
                    reconcile_daily_terminal=True,
                )
                events.append(self._terminal(decided["decision_result_path"]))
                completed_handoff_ids.append(str(handoff["handoff_id"]))
                continue
            if state.get("status") not in {"transcript_captured", "verified"}:
                try:
                    state = service.netdisk.advance_opencli(
                        job_id,
                        session=getattr(
                            self.args,
                            "xiaocao_enrichment_session",
                            self.args.enrichment_session,
                        ),
                        profile=self.args.opencli_profile,
                    )
                except EnrichmentError:
                    failed = service.netdisk.status(job_id)
                    proof = failed.get("ai_note_pretrigger_proof")
                    safe_pretrigger_retry = (
                        failed.get("status") == "ai_note_pretrigger_failed"
                        and isinstance(proof, dict)
                        and proof.get("click_dispatched") is False
                        and proof.get("target_bound") is True
                        and int(proof.get("template_no") or 0) == 1
                        and int(proof.get("button_matches") or 0) == 0
                        and int(
                            failed.get("ai_note_trigger_attempt") or 0
                        ) == 1
                    )
                    safe_claimed_capture_resume = (
                        failed.get("status") == "ai_note_claimed"
                        and int(
                            failed.get("ai_note_trigger_attempt") or 0
                        ) == 1
                        and not failed.get("ai_note_triggered_at")
                        and not failed.get("ai_note_submission_proof")
                    )
                    if not (
                        safe_pretrigger_retry
                        or safe_claimed_capture_resume
                    ):
                        raise
                    state = service.netdisk.advance_opencli(
                        job_id,
                        session=getattr(
                            self.args,
                            "xiaocao_enrichment_session",
                            self.args.enrichment_session,
                        ),
                        profile=self.args.opencli_profile,
                    )
            if state.get("status") == "transcript_captured":
                audit_path = _read_agent_path(
                    {
                        "event": "daily_xiaocao_audit_input_required",
                        "capture_job_id": handoff["capture_job_id"],
                        "transcript_path": state["transcript_path"],
                        "transcript_sha256": state["transcript_sha256"],
                        "audit_contract": _transcript_audit_contract(state),
                    },
                    "audit_path",
                )
                state = service.netdisk.verify_transcript(
                    job_id,
                    audit_path=audit_path,
                )
            if state.get("status") != "verified":
                waiting += 1
                state_status = str(state.get("status") or "provider_wait")
                waiting_item = {
                    "identity": str(handoff["capture_job_id"]),
                    "version_key": str(handoff.get("media_sha256") or job_id),
                    "name": str(
                        handoff.get("media_basename")
                        or state.get("video_basename")
                        or job_id
                    ),
                    "author": "小草",
                    "status": state_status,
                    "category": "provider_wait",
                    "code": (
                        "transcript_pending"
                        if state_status
                        in {"transcript_claimed", "transcript_requested"}
                        else state_status
                    ),
                    "stage": (
                        "cloud_transcript"
                        if state_status
                        in {"transcript_claimed", "transcript_requested"}
                        else "cloud_enrichment"
                    ),
                    "reconciliation": "exact_job_pending",
                }
                next_poll = state.get("next_poll_not_before")
                if isinstance(next_poll, str) and next_poll:
                    waiting_item["next_poll_not_before"] = next_poll
                waiting_items.append(waiting_item)
                continue
            semantic_request = _persist_semantic_request(
                {
                    "schema_version": 2,
                    "event": "daily_analysis_input_required",
                    "adapter": "xiaocao_live",
                    "source": "小草直播",
                    "author": "小草",
                    "title": str(
                        handoff.get("media_basename")
                        or handoff["capture_job_id"]
                    ),
                    "published_at": source_publication_time(handoff),
                    "source_event_date": handoff.get("source_event_date"),
                    "source_event_date_precision": handoff.get("source_event_date_precision"),
                    "source_time_basis": handoff.get("source_time_basis"),
                    "handoff_published_at": handoff["published_at"],
                    "captured_at": str(
                        handoff.get("captured_at") or handoff["published_at"]
                    ),
                    "media_type": "video",
                    "capture_job_id": handoff["capture_job_id"],
                    "source_identity": handoff["capture_job_id"],
                    "source_version_key": state["transcript_sha256"],
                    "handoff_id": str(
                        handoff.get("handoff_id") or handoff["capture_job_id"]
                    ),
                    "message_sha256": str(
                        handoff.get("handoff_sha256")
                        or handoff.get("media_sha256")
                    ),
                    "content_sha256": str(
                        handoff.get("handoff_sha256")
                        or handoff.get("media_sha256")
                    ),
                    "media_sha256": handoff.get("media_sha256"),
                    "media_identity": str(handoff.get("media_sha256") or ""),
                    "evidence_path": state["transcript_path"],
                    "evidence_sha256": state["transcript_sha256"],
                    "investment_claim_extraction": build_claim_extraction_request(
                        state["transcript_path"],
                        evidence_sha256=str(state["transcript_sha256"]),
                    ),
                    "required_content_value": (
                        "low_density|promoted(report_only|alert_eligible)"
                    ),
                },
                output_dir=Path(self.args.xiaocao_output_dir),
                request_id=str(handoff["capture_job_id"]),
            )
            bundle_path = _persisted_validated_bundle(semantic_request)
            reused_bundle = bundle_path is not None
            if bundle_path is None:
                bundle_path = _read_agent_path(semantic_request, "bundle_path")
            bundle_path = _require_canonical_semantic_artifact(
                bundle_path,
                semantic_request,
            )
            if reused_bundle:
                _record_structured_input_consumption(
                    semantic_request,
                    field="bundle_path",
                    path=bundle_path,
                )
            validate_decision_bundle(
                bundle_path,
                transcript_path=Path(state["transcript_path"]),
                transcript_sha256=str(state["transcript_sha256"]),
                handoff_id=str(
                    handoff.get("handoff_id") or handoff["capture_job_id"]
                ),
                source_identity=str(handoff["capture_job_id"]),
                source_version_key=str(state["transcript_sha256"]),
                media_identity=str(handoff.get("media_sha256") or "") or None,
            )
            context = DailyPublicationContext(
                adapter="xiaocao_live",
                source_identity=str(handoff["capture_job_id"]),
                publication_version=str(state["transcript_sha256"]),
                kol_id="kol-xiaocao",
                source="小草直播",
                source_published_at=source_publication_time(handoff),
                media_types=("video",),
                source_parts=({
                    "identity": str(handoff["capture_job_id"]),
                    "version": str(state["transcript_sha256"]),
                    "order": 1,
                    "size": 0,
                    "evidence_sha256": str(state["transcript_sha256"]),
                },),
            )
            decided = service.netdisk.decide(
                job_id,
                bundle_path=bundle_path,
                decision_output_dir=self.args.decision_output_dir,
                sender=_sender,
                pipeline=self._pipeline(context),
            )
            events.append(self._terminal(decided["decision_result_path"]))
            completed_handoff_ids.append(str(handoff["handoff_id"]))
        if events:
            return {
                "status": "completed",
                "events": events,
                "completed_handoff_ids": completed_handoff_ids,
            }
        if completed_handoff_ids:
            return {
                "status": "completed",
                "events": [],
                "completed_handoff_ids": completed_handoff_ids,
            }
        if waiting:
            return {
                "status": "waiting",
                "waiting_count": waiting,
                "waiting_items": waiting_items,
            }
        return {"status": "no_update"}

    def xiaocao_narrow_resume(
        self,
        surface: str,
        *,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        identity = _exact_progress_surface("xiaocao_handoff", surface)
        if identity == "source":
            return self.xiaocao(exclude_handoff_ids=exclude_handoff_ids)
        return self.xiaocao(
            only_identity=identity,
            exclude_handoff_ids=exclude_handoff_ids,
        )

    def xiaocao_structured_input(
        self,
        progress: WriterProgress,
        *,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        return _consume_structured_input(
            progress,
            lambda: self.xiaocao(
                only_identity=progress.item_identity,
                exclude_handoff_ids=exclude_handoff_ids,
            ),
        )

    def xiaocao_reconcile(
        self,
        progress: WriterProgress,
        *,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        raise DailyError(
            "Xiaocao has no authoritative "
            f"{progress.details['readback_operation']}"
        )

    def _remove_xiaocao_uploaded_media(self, identity, capture_id, *, standalone_dir=None) -> dict[str, Any]:
        from xiaocao.kol.xiaocao_handoff_cleanup import cleanup_uploaded_media
        from xiaocao.yangsheng.native import CaptureError

        root = self.args.xiaocao_wechat_output_dir
        shared = root.parent.parent
        capture = XiaocaoLiveCaptureDriver(root, decision_output=self.args.decision_output_dir,
                                           netdisk_output=shared / "kol_netdisk_enrichment")
        if standalone_dir is None:
            service = capture._service(identity)
        else:
            service = XiaocaoLiveService(
                standalone_dir, capture_ledger=shared / "kol_capture_jobs.jsonl",
                netdisk_output=shared / "kol_netdisk_enrichment",
                decision_output=self.args.decision_output_dir,
            )
        try:
            result = cleanup_uploaded_media(root, identity or capture_id, capture_id, service)
        except (EnrichmentError, CaptureError) as exc:
            code = str(exc)
            result = {"status": "retained", "reason": code if re.fullmatch(r"local_media_[a-z_]+", code)
                      else "local_media_receipt_or_usage_unverified"}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            result = {"status": "retained", "reason": "local_media_path_or_evidence_unverified"}
        if result.get("status") == "retained":
            service._append("local_cloud_media_retained", capture_job_id=capture_id,
                            reason=result["reason"])
        return result

    def _xiaocao_upload_cleanup(self, item, _capsule) -> dict[str, Any]:
        return self._remove_xiaocao_uploaded_media(item["identity"], item["capture_job_id"])

    def reconcile_xiaocao_local_media(self, *, apply_cleanup: bool) -> dict[str, Any]:
        from xiaocao.kol.enrichment_store import EnrichmentJobStore
        from xiaocao.kol.xiaocao_handoff_cleanup import audit_local_capture_files

        root = self.args.xiaocao_wechat_output_dir
        shared = root.parent.parent
        rows = audit_local_capture_files(
            root, shared_ledger=shared / "kol_capture_jobs.jsonl",
            netdisk_rows=EnrichmentJobStore(shared / "kol_netdisk_enrichment").read(),
        )
        candidates = [row for row in rows if row["cloud_ready"]]
        results = []
        if apply_cleanup:
            for row in candidates:
                standalone = Path(row["event_dir"]) if row["identity"] is None else None
                result = self._remove_xiaocao_uploaded_media(
                    row["identity"], row["capture_job_id"], standalone_dir=standalone,
                )
                results.append({**row, **result})
        return {
            "handoff_media_already_absent": sum(row["handoff"] and not row["present"] for row in rows),
            "uploaded_media_present": candidates, "cleanup_results": results,
            "unverified_upload_media_present": [row for row in rows if row["present"] and not row["cloud_ready"]],
        }

    def _xiaocao_subscription(self) -> XiaocaoWechatLiveSubscription:
        history = WechatCliHistoryReader(
            self.args.xiaocao_wechat_contact,
            executable=self.args.wechat_cli,
            limit=self.args.wechat_history_limit,
        )
        capture = XiaocaoLiveCaptureDriver(
            self.args.xiaocao_wechat_output_dir,
            decision_output=self.args.decision_output_dir,
        )
        if not hasattr(self, "_human_entry_session_id"):
            self._human_entry_session_id = uuid4().hex
        return XiaocaoWechatLiveSubscription(
            self.args.xiaocao_wechat_output_dir,
            history_reader=history,
            browser_exchange=_read_agent_json,
            handoff_exchange=self.publish_mailbox_handoff,
            before_handoff=self._xiaocao_upload_cleanup,
            capture_driver=capture,
            contact=self.args.xiaocao_wechat_contact,
            password=self.args.xiaocao_live_password,
            human_entry_session_id=self._human_entry_session_id,
            playback_route=XIAOCAO_PLAYBACK_ROUTE_WECHAT_MINI_PROGRAM,
        )
    def xiaocao_catalogue_bound(self) -> list[str]:
        return self._xiaocao_subscription().bound_catalogue_captures()

    def xiaocao_catalogue_pending(self) -> dict[str, Any]:
        return self._xiaocao_subscription().pending_catalogue_captures()

    def xiaocao_catalogue_media(self, resource: str, day: str) -> dict[str, Any]:
        """Validate one entitled catalogue video while transfer is unavailable."""
        from xiaocao.kol.catalogue_source import validate_catalogue_item
        from xiaocao.kol.recorded_flow import scan_catalogue

        sub = self._xiaocao_subscription()
        manifest = sub._load()
        bound = []
        for item in manifest["items"].values():
            source = item.get("catalogue_source") or {}
            if ((source.get("resource_id"), source.get("source_event_date")) == (resource, day)
                and item.get("activated") and item.get("capture_job_id")):
                validate_catalogue_item(item, item["identity"])
                bound.append(item["identity"])
        if len(bound) > 1:
            raise DailyError("exact catalogue resource has multiple bound captures")
        if bound:
            identity = bound[0]
        else:
            scan = scan_catalogue(sub, manifest, check_session=True, exact_resource=(resource, day))
            if scan is None:
                raise DailyError("exact catalogue media requires recorded-course mode")
            identities = scan["available_identities"]
            if len(identities) != 1:
                return {"status": "waiting", "code": "exact_catalogue_item_unavailable",
                        "held": scan["held"], "unresolved": [
                            row for row in scan["unresolved"] if row["resource_id"] == resource
                        ], "resource_id": resource, "event_date": day}
            identity = identities[0]
        return self.xiaocao_catalogue_media_for_identity(identity)

    def xiaocao_catalogue_media_for_identity(self, identity: str) -> dict[str, Any]:
        sub = self._xiaocao_subscription()
        while True:
            result = sub.run_once(
                opencli_session=self.args.xiaocao_enrichment_session,
                opencli_profile=self.args.opencli_profile,
                only_identity=identity,
                media_only=True,
            )
            if result.get("user_resume_required") or result.get("status") not in {
                "download_claimed", "download_retry_claimed", "downloading",
            }:
                return result
            _cloud_handoff_sleep(CLOUD_HANDOFF_POLL_SECONDS)

    def xiaocao_wechat(
        self,
        *,
        only_identity: str | None = None,
        discovery_only: bool = False,
    ) -> dict[str, Any]:
        subscription = self._xiaocao_subscription()
        if discovery_only:
            return subscription.discover()
        run_kwargs: dict[str, Any] = {
            "opencli_session": getattr(
                self.args,
                "xiaocao_enrichment_session",
                self.args.enrichment_session,
            ),
            "opencli_profile": self.args.opencli_profile,
        }
        if only_identity is not None:
            run_kwargs["only_identity"] = only_identity
            backfill_since = getattr(self.args, "xiaocao_backfill_since", None)
            if backfill_since is not None:
                run_kwargs["backfill_since"] = backfill_since
        return subscription.run_once(**run_kwargs)

    def xiaocao_recorded_terminal_repair(self, identity: str, *, replacement_binary: Path,
                                         replacement_sha256: str) -> dict[str, Any]:
        """Continue one proven terminal recording under the existing source slot."""
        from xiaocao.kol.recorded_terminal_repair import (
            _verify_terminal_original, observe_terminal_alias, prepare_terminal_revision,
            reconcile_terminal_preparation, resume_terminal_revision, restart_terminal_backend,
        )
        from xiaocao.yangsheng.capture import lifecycle_lease
        history = WechatCliHistoryReader(self.args.xiaocao_wechat_contact,
            executable=self.args.wechat_cli, limit=self.args.wechat_history_limit)
        capture = XiaocaoLiveCaptureDriver(self.args.xiaocao_wechat_output_dir,
            decision_output=self.args.decision_output_dir)
        if not hasattr(self, '_human_entry_session_id'):
            self._human_entry_session_id = uuid4().hex
        subscription = XiaocaoWechatLiveSubscription(self.args.xiaocao_wechat_output_dir,
            history_reader=history, browser_exchange=_read_agent_json,
            handoff_exchange=self.publish_mailbox_handoff, capture_driver=capture,
            before_handoff=self._xiaocao_upload_cleanup,
            contact=self.args.xiaocao_wechat_contact, password=self.args.xiaocao_live_password,
            human_entry_session_id=self._human_entry_session_id,
            playback_route=XIAOCAO_PLAYBACK_ROUTE_WECHAT_MINI_PROGRAM)
        item = subscription._load()['items'].get(identity)
        if not isinstance(item, dict) or item.get('identity') != identity:
            raise EnrichmentError('recorded terminal original is missing')
        service = capture._service(identity)
        current = service.capture_store.latest(item.get('capture_job_id')) or {}
        opts = ((current.get('download_task') or {}).get('meta') or {}).get('opts') or {}
        root = Path(str(opts.get('path') or ''))
        if not root.is_absolute():
            raise EnrichmentError('recorded terminal original output path is invalid')
        repair = current.get('media_repair') or {}
        if repair.get('state') == 'preparing':
            _verify_terminal_original(subscription,item,current)
            ready=service.start()
            if ready.get('capture_job_id')!=item['capture_job_id']:
                raise EnrichmentError('recorded terminal backend resumed another capture')
            tasks=service.sniffer.complete_tasks_for_reconciliation()
            exact=[task for task in tasks if task.get('id')==repair.get('task_id')]
            if len(exact)!=1:
                raise EnrichmentError('recorded terminal preparation provider state is ambiguous')
            meta=exact[0].get('meta') or {}; labels=meta.get('labels') or (meta.get('req') or {}).get('labels') or {}
            if not labels.get('media_repair_revision'):
                # Restarting the singleton drains any in-flight old request;
                # both sides of the restart must prove the same absent effect.
                restart_terminal_backend(subscription,service,item,output_root=root,replacement_binary=replacement_binary,
                                         replacement_sha256=replacement_sha256)
                repair=service.capture_store.latest(item['capture_job_id']).get('media_repair') or {}
        if repair.get('state') in {'preparing','prepared','resume_claimed','running'}:
            expected_status = 'download_failed' if repair['state']=='preparing' else 'downloading'
            if current.get('status')!=expected_status or item.get('status') in {'completed','handoff_ready'}:
                raise EnrichmentError('recorded terminal continuation is not an active original')
            _verify_terminal_original(subscription,item,current)
            ready=service.start()
            if ready.get('capture_job_id')!=item['capture_job_id']:
                raise EnrichmentError('recorded terminal backend resumed another capture')
            from xiaocao.kol.xiaocao_live import _sha256_file
            if _sha256_file(service.sniffer_binary)!=replacement_sha256:
                raise EnrichmentError('recorded terminal reconciler backend changed')
            if repair['state'] in {'preparing','prepared'}:
                with lifecycle_lease(closing=True):
                    reconcile_terminal_preparation(service,item,output_root=root)
                    resume_terminal_revision(service,item['capture_job_id'])
            else:
                resume_terminal_revision(service,item['capture_job_id'])
            return self.xiaocao_wechat(only_identity=identity)
        restart_terminal_backend(subscription,service,item,output_root=root,replacement_binary=replacement_binary,
                                 replacement_sha256=replacement_sha256)
        proof = observe_terminal_alias(subscription,item,service,output_root=root)
        with lifecycle_lease(closing=True):
            prepare_terminal_revision(service,item,proof,output_root=root)
            resume_terminal_revision(service,item['capture_job_id'])
        return self.xiaocao_wechat(only_identity=identity)

    def xiaocao_wechat_narrow_resume(
        self,
        surface: str,
    ) -> dict[str, Any]:
        identity = _exact_progress_surface(
            "xiaocao_wechat_live",
            surface,
        )
        if identity == "source":
            exact = getattr(getattr(self, "args", None), "source_identity", None)
            if exact:
                return self.xiaocao_wechat(only_identity=exact)
            return self.xiaocao_wechat()
        return self.xiaocao_wechat(only_identity=identity)

    def xiaocao_handoff_local(self) -> dict[str, Any]:
        capture = XiaocaoLiveCaptureDriver(
            self.args.xiaocao_wechat_output_dir,
            decision_output=self.args.decision_output_dir,
        )
        subscription = XiaocaoWechatLiveSubscription(
            self.args.xiaocao_wechat_output_dir,
            history_reader=lambda: {},
            browser_exchange=_read_agent_json,
            handoff_exchange=self.publish_mailbox_handoff,
            before_handoff=self._xiaocao_upload_cleanup,
            capture_driver=capture,
            contact=self.args.xiaocao_wechat_contact,
            password=self.args.xiaocao_live_password,
            playback_route=XIAOCAO_PLAYBACK_ROUTE_WECHAT_MINI_PROGRAM,
        )
        return subscription.dispatch_published_handoff()

    def xiaocao_cloud_handoff(
        self,
        identity: str,
        capture_job_id: str,
    ) -> dict[str, Any]:
        capture = XiaocaoLiveCaptureDriver(
            self.args.xiaocao_wechat_output_dir,
            decision_output=self.args.decision_output_dir,
        )
        subscription = XiaocaoWechatLiveSubscription(
            self.args.xiaocao_wechat_output_dir,
            history_reader=lambda: {},
            browser_exchange=_read_agent_json,
            handoff_exchange=self.publish_mailbox_handoff,
            before_handoff=self._xiaocao_upload_cleanup,
            capture_driver=capture,
            contact=self.args.xiaocao_wechat_contact,
            password=self.args.xiaocao_live_password,
            playback_route=XIAOCAO_PLAYBACK_ROUTE_WECHAT_MINI_PROGRAM,
        )
        return subscription.continue_cloud_handoff(
            identity,
            capture_job_id,
            opencli_session=getattr(
                self.args,
                "xiaocao_enrichment_session",
                self.args.enrichment_session,
            ),
            opencli_profile=self.args.opencli_profile,
        )

    def wechat_official_local(self) -> dict[str, Any]:
        publishers = tuple(self.args.wechat_official_publishers)
        reader = WechatCliOfficialAccountReader(
            publishers,
            executable=self.args.wechat_cli,
            within=self.args.wechat_official_within,
        )
        subscription = OfficialAccountSubscription(
            self.args.wechat_official_output_dir,
            reader=reader,
            handoff_exchange=self.publish_mailbox_handoff,
            publishers=publishers,
        )
        return subscription.run_once()

    def wechat_official_reconcile_exact(self, identity: str) -> dict[str, Any]:
        """Read back one existing local article claim; never scan or send a new item."""
        mailbox = self._mailbox()
        original_exchange = mailbox.exchange
        def read_only_exchange(request):
            if request.get('operation') != 'get_mailbox_message':
                raise EnrichmentError('official exact reconciliation cannot send')
            return original_exchange(request)
        mailbox.exchange = read_only_exchange
        subscription = OfficialAccountSubscription(
            self.args.wechat_official_output_dir,
            reader=lambda: (_ for _ in ()).throw(DailyError("exact reconciliation cannot scan")),
            handoff_exchange=mailbox.publish_handoff,
            publishers=tuple(self.args.wechat_official_publishers),
        )
        return subscription.reconcile_exact_handoff(identity, mailbox=mailbox)

    def wechat_official(
        self,
        handoff_id: str | None = None,
        *,
        only_identity: str | None = None,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        inbox = OfficialAccountInbox(self.args.wechat_official_output_dir)
        acquirer = OfficialAccountOpenCliAcquirer(
            self.args.wechat_official_output_dir / "opencli",
            opencli_profile=getattr(self.args, "opencli_profile", None),
        )
        if handoff_id is not None and only_identity is not None:
            raise DailyError("official exact selectors are mutually exclusive")
        if handoff_id is not None:
            target = inbox.get_item(handoff_id)
            if target is None:
                raise DailyError("official mailbox handoff import is missing")
            if target.get("status") == "decided":
                completed = inbox.verify_completed(handoff_id)
                return {
                    "status": "completed",
                    "events": [
                        self._terminal(completed["decision_result_path"])
                    ],
                    "completed_handoff_ids": [handoff_id],
                    "already_completed": True,
                }
            pending_items = [target]
        else:
            excluded = {str(value) for value in exclude_handoff_ids}
            pending_items = [
                item
                for item in inbox.pending_items()
                if str(item.get("handoff_id") or "") not in excluded
            ]
            if only_identity is not None:
                pending_items = [
                    item
                    for item in pending_items
                    if str(item.get("source_identity") or "") == only_identity
                ]
                if len(pending_items) != 1:
                    raise DailyError(
                        "official narrow target is not one exact pending item"
                    )
        pending = sorted(
            pending_items,
            key=lambda row: (
                str(row.get("published_at") or ""),
                str(row.get("source_identity") or ""),
            ),
        )
        if not pending:
            return {"status": "no_update"}
        events: list[dict[str, Any]] = []
        completed_handoff_ids: list[str] = []
        waiting_items: list[dict[str, Any]] = []
        for discovered in pending:
            try:
                item = inbox.acquire(discovered, acquirer=acquirer)
            except EnrichmentDiagnosticError as exc:
                if exc.diagnostic_code != "wechat_official_source_deleted":
                    raise
                terminal_state = inbox.finalize_source_unavailable(
                    str(discovered["handoff_id"])
                )
                events.append(
                    self._terminal(terminal_state["decision_result_path"])
                )
                completed_handoff_ids.append(str(discovered["handoff_id"]))
                continue
            image_request = inbox.prepare_image_request(item)
            if image_request is not None:
                try:
                    image_notes_path = _read_agent_path(
                        image_request,
                        "image_notes_path",
                    )
                except SemanticInputUnavailable as exc:
                    waiting_items.append({
                        "identity": str(item["source_identity"]),
                        "version_key": str(item["raw_markdown_sha256"]),
                        "name": str(item["title"]),
                        "author": str(item["author"]),
                        "status": "waiting_image_notes",
                        "stage": "waiting_image_notes",
                        "image_request_path": str(
                            exc.request.get("image_request_path") or ""
                        ),
                        "raw_markdown_path": str(item["raw_markdown_path"]),
                        "raw_markdown_sha256": str(
                            item["raw_markdown_sha256"]
                        ),
                        "image_count": int(item["image_count"]),
                        "external_business_effects_replayed": False,
                    })
                    break
                item = inbox.materialize_evidence(
                    item,
                    image_notes_path=image_notes_path,
                )
            elif item.get("status") != "evidence_ready":
                item = inbox.materialize_evidence(item)
            request = inbox.prepare_analysis_request(item)
            bundle_path = _persisted_validated_bundle(request)
            reused_bundle = bundle_path is not None
            if bundle_path is None:
                try:
                    bundle_path = _read_agent_path(request, "bundle_path")
                except SemanticInputUnavailable as exc:
                    waiting_items.append(
                        _semantic_waiting_item(
                            exc.request,
                            identity=str(item["source_identity"]),
                            version_key=str(item["publication_version"]),
                            name=str(item["title"]),
                            author=str(item["author"]),
                        )
                    )
                    break
            bundle_path = _require_canonical_semantic_artifact(
                bundle_path,
                request,
            )
            if reused_bundle:
                _record_structured_input_consumption(
                    request,
                    field="bundle_path",
                    path=bundle_path,
                )
            evidence_path = Path(str(item["evidence_path"])).resolve()
            context = DailyPublicationContext(
                adapter="wechat_official_account",
                source_identity=str(item["source_identity"]),
                publication_version=str(item["publication_version"]),
                kol_id=str(item["kol_id"]),
                source="微信公众号",
                source_published_at=str(item["published_at"]),
                media_types=("text",),
                source_parts=({
                    "identity": str(item["source_identity"]),
                    "version": str(item["publication_version"]),
                    "order": 1,
                    "size": evidence_path.stat().st_size,
                    "evidence_sha256": str(item["evidence_sha256"]),
                },),
            )
            decided = inbox.decide(
                item,
                bundle_path=bundle_path,
                pipeline=self._pipeline(context),
                sender=_sender,
            )
            events.append(self._terminal(decided["decision_result_path"]))
            completed_handoff_ids.append(str(item["handoff_id"]))
        if events:
            return {
                "status": "completed",
                "events": events,
                "completed_handoff_ids": completed_handoff_ids,
                "waiting_count": len(waiting_items),
                "waiting_items": waiting_items,
            }
        return {
            "status": "waiting",
            "waiting_count": len(waiting_items),
            "waiting_items": waiting_items,
        }

    def wechat_official_narrow_resume(
        self,
        surface: str,
        *,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        identity = _exact_progress_surface(
            "wechat_official_accounts",
            surface,
        )
        if identity == "source":
            return self.wechat_official(
                exclude_handoff_ids=exclude_handoff_ids
            )
        return self.wechat_official(
            only_identity=identity,
            exclude_handoff_ids=exclude_handoff_ids,
        )

    def wechat_official_structured_input(
        self,
        progress: WriterProgress,
        *,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        return _consume_structured_input(
            progress,
            lambda: self.wechat_official(
                only_identity=progress.item_identity,
                exclude_handoff_ids=exclude_handoff_ids,
            ),
        )

    def wechat_official_reconcile(
        self,
        progress: WriterProgress,
        *,
        exclude_handoff_ids: Collection[str] = (),
    ) -> dict[str, Any]:
        raise DailyError(
            "official adapter has no authoritative "
            f"{progress.details['readback_operation']}"
        )

    def viewpoints(self) -> dict[str, Any]:
        trigger_dir = self.args.output_dir / "viewpoint_triggers"
        receipt_dir = self.args.output_dir / "viewpoint_receipts"
        if not trigger_dir.is_dir():
            return {"status": "no_update"}
        terminals = []
        for path in sorted(trigger_dir.glob("*.json")):
            if path.stat().st_size > MAX_HANDOFF_BYTES:
                raise DailyError("viewpoint trigger exceeds the small-payload boundary")
            trigger_sha = hashlib.sha256(path.read_bytes()).hexdigest()
            receipt_path = receipt_dir / f"{trigger_sha}.json"
            if receipt_path.is_file():
                try:
                    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                    terminal = receipt["terminal"]
                except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
                    raise DailyError(
                        "viewpoint maintenance receipt is invalid"
                    ) from exc
                terminals.append(terminal)
                continue
            request = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(request, dict):
                raise DailyError("viewpoint trigger must be a JSON object")
            current = read_published_publication(
                self._lianghui_client(),
                str(request.get("report_id") or ""),
            )
            if request.get("operation") == "initial_projection":
                candidate = build_initial_projection_candidate(current, request)
            elif request.get("operation") == "classification_backfill":
                candidate = build_classification_backfill_candidate(
                    current, request
                )
            else:
                candidate = build_triggered_evaluation_candidate(current, request)
            if candidate.get("already_published") is True:
                state = self.publications.status(candidate["publication_key"])
                if state.get("completed") is not True:
                    raise DailyError(
                        "published viewpoint lacks its durable local receipt"
                    )
            else:
                self.publications.prepare(
                    candidate["publication_key"],
                    candidate["records"],
                    candidate["publish_request"],
                    metadata=candidate["metadata"],
                )
                state = self.publications.run(
                    candidate["publication_key"],
                    self._lianghui_client(),
                )
            if request.get("operation") == "initial_projection":
                terminal = initial_projection_terminal(candidate, state)
            else:
                terminal = triggered_evaluation_terminal(candidate, state)
            if request.get("operation") != "classification_backfill":
                self.prepare_trading_sources(state)
            terminals.append(terminal)
            receipt_dir.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "trigger_sha256": trigger_sha,
                        "terminal": terminal,
                    },
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        return (
            {"status": "completed", "events": terminals}
            if terminals
            else {"status": "no_update"}
        )

    def viewpoints_reconcile(
        self,
        progress: WriterProgress,
    ) -> dict[str, Any]:
        raise DailyError(
            "viewpoint adapter has no authoritative "
            f"{progress.details['readback_operation']}"
        )


def _source_repair_context(progress: WriterProgress) -> dict[str, Any]:
    failure = progress.failure
    adapter = str(failure.get("adapter") or "")
    subject_id = hashlib.sha256(
        (
            "kol-source-repair\n"
            f"{adapter}\n"
            f"{progress.item_identity}"
        ).encode("utf-8")
    ).hexdigest()
    return {
        "adapter": adapter,
        "message_id": subject_id,
        "content_sha256": str(progress.details["affected_set_digest"]),
        "failure_fingerprint": progress.failure_fingerprint,
        "failure_revision": str(failure["failure_revision"]),
        "category": str(failure["category"]),
        "code": str(failure["code"]),
        "stage": str(failure["stage"]),
        "claim_receipt_summary": dict(
            progress.details["claim_receipt_summary"]
        ),
        "targeted_test_profile": str(
            progress.details["targeted_test_profile"]
        ),
    }


def _source_repair_slot(service: DailyCoordinator) -> str:
    binding = _automation_slot_binding(service._beijing_now())
    current = binding.get("automation_slot_start") or service._beijing_now()
    return current.strftime("%Y-%m-%dT%H:00+08:00")


def _automation_slot_binding(now: datetime) -> dict[str, datetime]:
    raw_slot = os.environ.get("XIAOCAO_AUTOMATION_HOUR_START_AT")
    raw_acquired = os.environ.get("XIAOCAO_AUTOMATION_ACQUIRED_AT")
    if not raw_slot and not raw_acquired:
        return {}
    if not raw_slot:
        raise DailyError("automation acquisition time lacks a slot")
    try:
        slot = datetime.fromisoformat(raw_slot)
        acquired = datetime.fromisoformat(raw_acquired) if raw_acquired else None
        slot = validate_automation_slot(slot, acquired, now)
    except ValueError as exc:
        raise DailyError(str(exc)) from exc
    binding = {"automation_slot_start": slot}
    if acquired is not None:
        binding["automation_acquired_at"] = acquired
    return binding


def _source_effect_reconciliation_progress(
    service: DailyCoordinator,
    adapter: str,
    identity: str,
    *,
    runtime: DailyRuntime | None = None,
) -> WriterProgress:
    status = service.status()
    last_sweep = status.get("last_sweep")
    states = (
        last_sweep.get("source_states")
        if isinstance(last_sweep, dict)
        else None
    )
    matches = [
        row
        for row in (states if isinstance(states, list) else [])
        if isinstance(row, dict) and row.get("name") == adapter
    ]
    if len(matches) != 1 or not isinstance(
        matches[0].get("writer_progress"),
        dict,
    ):
        raise DailyError("source effect readback lost its active progress")
    progress = WriterProgress.from_dict(matches[0]["writer_progress"])
    if (
        progress.status == "reconcile_required"
        and progress.item_identity == identity
    ):
        return progress
    if (
        adapter == "subscription_video"
        and runtime is not None
    ):
        # The latest source summary may belong to a different, completed
        # object. Read-only reconciliation is bound by the exact pending
        # item and its durable claim, not that companion's summary.
        return runtime.videos_blocked_reconciliation_progress(identity)
    raise DailyError("source effect readback target is not active")


def _source_repair_validation_progress(
    service: DailyCoordinator,
    adapter: str,
    failure_fingerprint: str,
    item_identity: str | None = None,
) -> WriterProgress:
    # Reject a fingerprint shared by different originals before any active
    # projection can silently select one of those originals.
    exact_progress = service.convergence.progress_for_fingerprint(
        adapter, failure_fingerprint, **({"item_identity": item_identity} if item_identity else {}),
    )
    if item_identity is not None:
        if exact_progress is None:
            raise DailyError("source repair target is not the active fingerprint")
        return exact_progress
    progress = service.convergence.active_progress(adapter)
    if progress is None:
        pending = service.convergence.pending_resume(adapter)
        if pending is not None:
            progress = pending[0]
    if progress is None:
        status = service.status()
        last_sweep = status.get("last_sweep")
        states = (
            last_sweep.get("source_states")
            if isinstance(last_sweep, dict)
            else None
        )
        matches = [
            row
            for row in (states if isinstance(states, list) else [])
            if isinstance(row, dict) and row.get("name") == adapter
        ]
        if (
            len(matches) == 1
            and isinstance(matches[0].get("writer_progress"), dict)
            and isinstance(last_sweep, dict)
        ):
            candidate = WriterProgress.from_dict(
                matches[0]["writer_progress"]
            )
            if (
                candidate.status == "repair_required"
                and candidate.failure_fingerprint == failure_fingerprint
            ):
                service.convergence.record(
                    candidate,
                    slot=str(last_sweep.get("slot") or ""),
                )
                progress = candidate
    if progress is None or progress.failure_fingerprint != failure_fingerprint:
        if exact_progress is not None:
            progress = exact_progress
    if (
        progress is None
        or progress.failure_fingerprint != failure_fingerprint
    ):
        raise DailyError("source repair target is not the active fingerprint")
    return progress


def _resume_source_repair_outcome(
    runtime: DailyRuntime,
    adapter: str,
    surface: str,
    *,
    failure_code: str | None = None,
    provider_recovery_target: dict[str, str] | None = None,
) -> dict[str, Any]:
    if adapter == "lv_text_image" and failure_code == "lianghui_mcp_request_failed":
        target = runtime.lv_household_recovery_target()
        if provider_recovery_target is not None and target != provider_recovery_target:
            raise DailyError("household recovery retained bundle changed after validation")
        declared_identity = _exact_progress_surface(adapter, surface)
        if declared_identity not in {"source", target["source_identity"]}:
            raise DailyError("household recovery source identity changed")
        surface = f"{adapter}:{target['source_identity']}"
    if (
        adapter == "subscription_video"
        and failure_code == "cloud_transfer_unobserved_reconciled_absent"
    ):
        identity = _exact_progress_surface(adapter, surface)
        progress = runtime.videos_blocked_reconciliation_progress(identity)
        outcome, receipt = DailyCoordinator._reconciliation_result(
            progress, runtime.videos_reconcile(progress),
        )
        # Closing the obsolete repair must consume the exact claim readback,
        # not reenter acquisition or replenish the exhausted transfer budget.
        return _classified_narrow_source(
            adapter,
            lambda _surface: {**outcome, "reconciliation_receipt": receipt},
        )(surface)
    narrow_runner = (
        runtime.lv_filtered_image_reconcile
        if (
            adapter == "lv_text_image"
            and failure_code == "provider_download_filtered"
        )
        else _source_cli_narrow_runner(runtime, adapter)
    )
    outcome = _classified_narrow_source(adapter, narrow_runner)(surface)
    if adapter != "xiaocao_wechat_live":
        return outcome
    followed = _follow_cloud_handoff(runtime, outcome)
    if followed is None:
        return outcome
    return _classified_narrow_source(
        adapter,
        lambda _surface: followed,
    )(surface)


def _resume_source_wait(runtime: DailyRuntime, args: argparse.Namespace) -> dict[str, Any]:
    """Keep the original network guardian around a resumed local capture."""
    from contextlib import nullcontext
    from xiaocao.kol.human_playback import human_capture_network_owner
    owner = (human_capture_network_owner(args.xiaocao_wechat_output_dir.parent / 'native_share_bridge.json')
             if args.source_adapter == 'xiaocao_wechat_live' else nullcontext())
    with owner:
        return DailyCoordinator(args.output_dir).resume_wait(
            {'name': args.source_adapter,
             'narrow_resume': lambda surface: _resume_source_repair_outcome(runtime,args.source_adapter,surface)},
            item_identity=args.source_identity,
        )


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "run",
            "prepare-trading-sources",
            "viewpoints",
            "capture-local",
            "capture-xiaocao-item",
            "capture-xiaocao-handoff",
            "cleanup-xiaocao-media",
            "capture-wechat-official",
            "import-wechat-official",
            "process-xiaocao-handoff",
            "process-wechat-official",
            "resume-mailbox",
            "validate-repair",
            "validate-source-repair",
            "resume-source-repair",
            "resume-source-wait",
            "resume-source-user-action",
            "resume-source-input",
            "reconcile-source-effect",
            "reconcile-source-terminal",
            "status",
            "audit",
            "convergence-report",
            "stability-acceptance",
            "record-peer-gate",
            "rollout-readback",
        ),
    )
    parser.add_argument("--config", type=Path, default=Path("xiaocao.yaml"))
    parser.add_argument("--lianghui-config", type=Path)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--decision-output-dir", type=Path, default=DEFAULT_DECISIONS)
    parser.add_argument("--lv-output-dir", type=Path, default=DEFAULT_LV_OUTPUT)
    parser.add_argument("--video-output-dir", type=Path, default=DEFAULT_VIDEO_OUTPUT)
    parser.add_argument(
        "--xiaocao-output-dir", type=Path, default=DEFAULT_XIAOCAO_OUTPUT
    )
    parser.add_argument(
        "--xiaocao-wechat-output-dir",
        type=Path,
        default=DEFAULT_XIAOCAO_WECHAT_OUTPUT,
    )
    parser.add_argument(
        "--wechat-official-output-dir",
        type=Path,
        default=DEFAULT_WECHAT_OFFICIAL_OUTPUT,
    )
    parser.add_argument(
        "--mailbox-output-dir",
        type=Path,
        default=DEFAULT_MAILBOX_OUTPUT,
    )
    parser.add_argument("--mailbox-message-id")
    parser.add_argument("--publication-key")
    parser.add_argument("--trading-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--source-adapter")
    parser.add_argument(
        "--local-capture", action="store_true",
        help="Resume a local official-account capture repair without remote processing",
    )
    parser.add_argument("--source-identity")
    parser.add_argument("--apply-media-cleanup", action="store_true",
                        help="Apply exact completed-upload cleanup; default is ledger audit")
    parser.add_argument("--xiaocao-catalogue-media", nargs=2, metavar=("RESOURCE", "DATE"),
                        help="Validate one exact catalogue recording locally without dispatching a transfer")
    parser.add_argument("--recorded-terminal-binary", type=Path)
    parser.add_argument("--recorded-terminal-sha256")
    parser.add_argument(
        "--xiaocao-backfill-since",
        help="Explicit one-item historical capture authorization (YYYY-MM-DD); never for scheduled sweeps",
    )
    parser.add_argument("--failure-fingerprint")
    parser.add_argument("--repair-revision")
    parser.add_argument("--period-start")
    parser.add_argument("--period-end")
    parser.add_argument(
        "--wechat-official-publisher",
        dest="wechat_official_publishers",
        action="append",
        default=list(DEFAULT_WECHAT_OFFICIAL_PUBLISHERS),
    )
    parser.add_argument(
        "--wechat-official-within",
        default=DEFAULT_WECHAT_OFFICIAL_WITHIN,
    )
    parser.add_argument("--wechat-cli", type=Path, default=DEFAULT_WECHAT_CLI)
    parser.add_argument(
        "--xiaocao-wechat-contact",
        default=DEFAULT_XIAOCAO_WECHAT_CONTACT,
    )
    parser.add_argument("--wechat-history-limit", type=int, default=80)
    parser.add_argument("--xiaocao-live-password", default="666")
    parser.add_argument("--opencli-profile")
    parser.add_argument("--lv-session", default="xiaocao-lv-subscription")
    parser.add_argument("--private-session", default="xiaocao-lv-subscription")
    parser.add_argument("--enrichment-session", default="xiaocao-lv-subscription")
    parser.add_argument(
        "--xiaocao-enrichment-session",
        default="site:baidu-netdisk",
    )
    args = parser.parse_args()
    if args.apply_media_cleanup and args.command != "cleanup-xiaocao-media":
        parser.error("--apply-media-cleanup requires cleanup-xiaocao-media")
    if args.xiaocao_catalogue_media:
        resource, day = args.xiaocao_catalogue_media
        if (args.command != "capture-xiaocao-item" or args.source_identity or args.xiaocao_backfill_since
            or args.recorded_terminal_binary or not re.fullmatch(r"v_[0-9a-f]{24}", resource)
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)):
            parser.error("--xiaocao-catalogue-media requires an exact resource and date on capture-xiaocao-item")
    if args.local_capture and (
        args.command != "resume-source-repair"
        or args.source_adapter != "wechat_official_accounts"
    ):
        parser.error("--local-capture requires an official-account source repair")
    if bool(args.recorded_terminal_binary) != bool(args.recorded_terminal_sha256):
        parser.error("recorded terminal repair requires binary and SHA-256 together")
    if args.recorded_terminal_binary and (args.command != "capture-xiaocao-item" or not args.source_identity):
        parser.error("recorded terminal repair requires an exact capture-xiaocao-item")
    if args.xiaocao_backfill_since is not None and (
        args.command != "capture-xiaocao-item" or not args.source_identity
    ):
        parser.error("--xiaocao-backfill-since requires capture-xiaocao-item and --source-identity")
    if _completion_journal is not None:
        _completion_journal.start(args)
    if args.command == "prepare-trading-sources":
        if not args.publication_key:
            raise DailyError("prepare-trading-sources requires publication key")
        runtime = DailyRuntime(args)
        _print(runtime.prepare_trading_sources(runtime.publications.status(args.publication_key)))
        return 0
    if args.command in {"capture-local", "capture-xiaocao-item", "capture-xiaocao-handoff"}:
        # Applies only to this explicitly invoked local pipeline and its children.
        os.environ["PATH"] = capture_runtime_environment()["PATH"]
    if args.command == "import-wechat-official":
        try:
            line = sys.stdin.readline()
            capsule = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DailyError(
                "official-account import requires one JSON capsule line on stdin"
            ) from exc
        _print(
            OfficialAccountInbox(
                args.wechat_official_output_dir
            ).import_capsule(capsule)
        )
        return 0
    if args.command == "process-wechat-official":
        runtime = DailyRuntime(args)
        result = _standalone_writer_result(
            "wechat_official_accounts",
            runtime.wechat_official,
        )
        if result.get("status") != "no_update":
            _print(result)
        return 0
    if args.command == "process-xiaocao-handoff":
        runtime = DailyRuntime(args)
        result = _standalone_writer_result(
            "xiaocao_handoff",
            runtime.xiaocao,
        )
        if result.get("status") != "no_update":
            _print(result)
        return 0
    if args.command == "resume-mailbox":
        if not args.mailbox_message_id:
            raise DailyError("resume-mailbox requires message id")
        result = DailyRuntime(args).resume_mailbox(
            args.mailbox_message_id,
            repair_revision=args.repair_revision,
        )
        _print({"mailbox_repair_resume": result})
        return 0
    if args.command == "resume-source-wait":
        if not args.source_adapter or not args.source_identity:
            raise DailyError(
                "resume-source-wait requires source adapter and identity"
            )
        runtime = DailyRuntime(args)
        result = _resume_source_wait(runtime, args)
        _print({"source_wait_resume": result})
        return 0
    if args.command == "resume-source-user-action":
        if not args.source_adapter or not args.source_identity:
            raise DailyError(
                "resume-source-user-action requires source adapter and identity"
            )
        if args.source_adapter != "subscription_video":
            raise DailyError(
                "resume-source-user-action adapter has no exact CLI binding"
            )
        runtime = DailyRuntime(args)
        result = DailyCoordinator(args.output_dir).resume_user_action(
            {
                "name": args.source_adapter,
                "narrow_resume": lambda surface: _resume_source_repair_outcome(
                    runtime,
                    args.source_adapter,
                    surface,
                ),
            },
            item_identity=args.source_identity,
        )
        _print({"source_user_action_resume": result})
        return 0
    if args.command == "resume-source-input":
        if not args.source_adapter or not args.source_identity:
            raise DailyError(
                "resume-source-input requires source adapter and identity"
            )
        runtime = DailyRuntime(args)
        progress, structured_input = _source_cli_structured_input_binding(
            runtime,
            args.source_adapter,
            args.source_identity,
        )
        result = DailyCoordinator(args.output_dir).resume_structured_input(
            {
                "name": args.source_adapter,
                "structured_input": structured_input,
            },
            progress=progress,
        )
        _print({"source_input_resume": result})
        return 0
    if args.command == "reconcile-source-effect":
        if not args.source_adapter or not args.source_identity:
            raise DailyError(
                "reconcile-source-effect requires source adapter and identity"
            )
        if args.source_adapter != "subscription_video":
            raise DailyError(
                "reconcile-source-effect adapter has no exact CLI binding"
            )
        service = DailyCoordinator(args.output_dir)
        runtime = DailyRuntime(args)
        progress = _source_effect_reconciliation_progress(
            service,
            args.source_adapter,
            args.source_identity,
            runtime=runtime,
        )
        result = service.resume_reconciliation(
            {
                "name": args.source_adapter,
                "reconcile": runtime.videos_reconcile,
            },
            progress=progress,
        )
        _print({"source_effect_reconciliation": result})
        return 0
    if args.command == "reconcile-source-terminal":
        if not args.source_adapter or not args.source_identity:
            raise DailyError(
                "reconcile-source-terminal requires source adapter and identity"
            )
        runtime = DailyRuntime(args)
        progress, reconcile = _source_cli_terminal_binding(
            runtime,
            args.source_adapter,
            args.source_identity,
        )
        result = DailyCoordinator(args.output_dir).resume_reconciliation(
            {
                "name": args.source_adapter,
                "reconcile": reconcile,
            },
            progress=progress,
        )
        _print({"source_terminal_reconciliation": result})
        return 0
    if args.command == "validate-repair":
        if not args.mailbox_message_id:
            raise DailyError("validate-repair requires message id")
        result = DailyRuntime(args).validate_repair(
            args.mailbox_message_id,
            repair_revision=args.repair_revision,
        )
        _print({"repair_validation": result})
        return 0
    if args.command == "validate-source-repair":
        if not args.source_adapter or not args.failure_fingerprint:
            raise DailyError(
                "validate-source-repair requires source adapter and fingerprint"
        )
        service = DailyCoordinator(args.output_dir)
        repair_slot = _source_repair_slot(service)
        progress = _source_repair_validation_progress(
            service,
            args.source_adapter,
            args.failure_fingerprint,
            args.source_identity,
        )
        ledger = RepairValidationLedger(
            args.mailbox_output_dir / "repair_validation.jsonl"
        )
        runtime = DailyRuntime(args)
        validator = RepairValidationService(
            Path(__file__).resolve().parents[1],
            ledger=ledger,
            provider_recovery_probe=lambda: _load_household_context_with_retry(
                runtime._lianghui_client()
            ),
        )
        context = _source_repair_context(progress)
        if context["targeted_test_profile"] == "kol_lv_text_image_household_context":
            context["provider_recovery_target"] = runtime.lv_household_recovery_target()
        receipt = validator.validate(
            context,
            repair_revision=args.repair_revision,
        )
        closure = service.convergence.close_repair(
            progress.failure_fingerprint,
            repair_receipt=receipt,
            validation_ledger=ledger,
            slot=repair_slot,
            item_identity=args.source_identity,
            expected_progress=progress,
        )
        _print({
            "source_repair_validation": receipt.to_dict(),
            "repair_closure": closure,
        })
        return 0
    if args.command == "resume-source-repair":
        from contextlib import nullcontext
        from xiaocao.kol.human_playback import human_capture_network_owner
        if not args.source_adapter or not args.failure_fingerprint:
            raise DailyError(
                "resume-source-repair requires source adapter and fingerprint"
            )
        service = DailyCoordinator(args.output_dir)
        repair_slot = _source_repair_slot(service)
        owner = (human_capture_network_owner(args.xiaocao_wechat_output_dir.parent / "native_share_bridge.json")
                 if args.source_adapter == "xiaocao_wechat_live" else nullcontext())
        with owner:
            with service._source_locked(args.source_adapter):
                pending = service.convergence.pending_resume(
                    args.source_adapter,
                    **({"item_identity": args.source_identity} if args.source_identity else {}),
                )
                if pending is None and args.source_identity:
                    pending = service.convergence.pending_resume(
                        args.source_adapter,
                        narrow_resume_surface=f"{args.source_adapter}:source",
                        failure_fingerprint=args.failure_fingerprint,
                    )
                if pending is None:
                    raise DailyError("source repair has no validated narrow resume")
                progress, closure = pending
                if progress.failure_fingerprint != args.failure_fingerprint:
                    raise DailyError("source repair fingerprint changed before resume")
                repair_revision = str(
                    (closure.get("repair_receipt") or {}).get("repair_revision") or ""
                )
                if not re.fullmatch(r"[0-9a-f]{40}", repair_revision):
                    raise DailyError("source repair closure lost its repair revision")
                if args.repair_revision and args.repair_revision != repair_revision:
                    raise DailyError("source repair revision changed before resume")
                args.repair_revision = repair_revision
                runtime = DailyRuntime(args)
                surface = str(progress.details["narrow_resume_surface"])
                outcome = _resume_source_repair_outcome(
                    runtime,
                    args.source_adapter,
                    surface,
                    failure_code=str(progress.details["failure"]["code"]),
                    provider_recovery_target=(
                        {name: closure["repair_receipt"]["provider_recovery"][name]
                         for name in ("source_identity", "bundle_sha256")}
                        if closure["repair_receipt"].get("provider_recovery") is not None
                        else None
                    ),
                )
                following = WriterProgress.from_dict(outcome["writer_progress"])
                if following.status == "user_action_required":
                    outcome["notification_sent"] = service.notify_user_action(
                        source=args.source_adapter,
                        blocker_key=str(following.details["blocker_identity"]),
                        action=str(following.details["action"]),
                        blocker_sender=_sender,
                    )
                resume_receipt = service.record_repair_resume(
                    args.source_adapter,
                    prior=progress,
                    outcome=outcome,
                    following=following,
                    slot=repair_slot,
                )
            _print({
                "source_repair_resume": outcome,
                "repair_resume_receipt": resume_receipt,
            })
            return 0
    service = DailyCoordinator(args.output_dir)
    service.mailbox_output_dir = args.mailbox_output_dir.expanduser().resolve()
    if args.command == "status":
        value = service.status()
        if value.get("ledger_available") is False:
            _print(value)
            return 0
        value["latest_lv_video_goal"] = _latest_lv_video_goal(
            args.video_output_dir,
            service.events(),
        )
        value["wechat_official_accounts"] = OfficialAccountInbox(
            args.wechat_official_output_dir
        ).status()
        _print(value)
        return 0
    if args.command == "audit":
        value = service.audit()
        if value.get("ledger_available") is False:
            _print(value)
            return 0
        value["latest_lv_video_goal"] = _latest_lv_video_goal(
            args.video_output_dir,
            service.events(),
        )
        value["wechat_official_accounts"] = OfficialAccountInbox(
            args.wechat_official_output_dir
        ).status()
        _print(value)
        return 0
    if args.command == "convergence-report":
        _print(service.convergence_report(
            period_start=args.period_start,
            period_end=args.period_end,
        ))
        return 0
    if args.command == "stability-acceptance":
        _print(service.stability_acceptance_report(as_of=args.period_end))
        return 0
    if args.command == "record-peer-gate":
        try:
            payload = json.loads(sys.stdin.readline())
        except json.JSONDecodeError as exc:
            raise DailyError(
                "record-peer-gate requires one JSON object on stdin"
            ) from exc
        if not isinstance(payload, dict) or set(payload) != {
            "gate_result",
            "attempt_count",
            "elapsed_ms",
        }:
            raise DailyError(
                "record-peer-gate requires gate_result, attempt_count, and elapsed_ms"
            )
        receipt = service.convergence.record_peer_gate(payload)
        _print({"peer_gate_observed": receipt})
        return 0
    if args.command == "rollout-readback":
        try:
            payload = json.loads(sys.stdin.readline())
        except json.JSONDecodeError as exc:
            raise DailyError(
                "rollout-readback requires one JSON object on stdin"
            ) from exc
        rollout_fields = {
            "readback",
            "automation_evidence",
            "baseline",
            "slot",
        }
        if not isinstance(payload, dict) or not (
            set(payload) <= rollout_fields | {"restart_after_failed_acceptance"}
            and rollout_fields <= set(payload)
        ):
            raise DailyError(
                "rollout-readback requires readback, Automation evidence, baseline, and slot"
            )
        readback = RolloutReadback.from_dict(payload["readback"])
        _verify_rollout_evidence(
            readback,
            payload["automation_evidence"],
            args=args,
        )
        receipt = service.convergence.record_rollout_readback(
            readback,
            slot=str(payload["slot"]),
            baseline=payload["baseline"],
            restart_after_failed_acceptance=payload.get(
                "restart_after_failed_acceptance",
                False,
            ),
        )
        _print({"rollout_readback": receipt})
        return 0
    if args.command == "capture-local":
        from xiaocao.kol.human_playback import human_capture_network_owner
        with human_capture_network_owner(args.xiaocao_wechat_output_dir.parent / "native_share_bridge.json"):
            runtime = DailyRuntime.__new__(DailyRuntime)
            runtime.args = args
            mailbox_reconciliation = runtime.reconcile_local_mailbox()
            if mailbox_reconciliation:
                _print({"mailbox_reconciliation": mailbox_reconciliation})
            try:
                media_audit = runtime.reconcile_xiaocao_local_media(apply_cleanup=False)
                if media_audit["uploaded_media_present"]:
                    with service._source_locked("xiaocao_wechat_live"):
                        media_cleanup = runtime.reconcile_xiaocao_local_media(apply_cleanup=True)
                    if media_cleanup["cleanup_results"]:
                        _print({"uploaded_local_media_cleanup": media_cleanup["cleanup_results"]})
            except SourceExecutionBusy:
                pass
            except (EnrichmentError, OSError, ValueError, KeyError):
                _print({"uploaded_local_media_cleanup": {"status": "retained", "reason": "media_audit_unverified"}})
            result = service.run(
                [
                    SourceAdapter(**source).coordinator_entry()
                    for source in [{
                    "name": "xiaocao_wechat_live",
                    "priority": 10,
                    "run": _classified_source(
                        "xiaocao_wechat_live", runtime.xiaocao_wechat
                    ),
                    "discover": _classified_source(
                        "xiaocao_wechat_live",
                        lambda: runtime.xiaocao_wechat(discovery_only=True),
                    ),
                    "narrow_resume": _classified_narrow_source(
                        "xiaocao_wechat_live",
                        runtime.xiaocao_wechat_narrow_resume,
                    ),
                    "reconcile": _classified_progress_source(
                        "xiaocao_wechat_live",
                        _missing_progress_operation(
                            "xiaocao_wechat_live", "authoritative reconciliation"
                        ),
                    ),
                }, {
                    "name": "wechat_official_accounts",
                    "priority": 20,
                    "run": _classified_source(
                        "wechat_official_accounts", runtime.wechat_official_local
                    ),
                    "narrow_resume": _classified_narrow_source(
                        "wechat_official_accounts",
                        lambda surface: _adapter_scope_resume(
                            "wechat_official_accounts",
                            surface,
                            runtime.wechat_official_local,
                        ),
                    ),
                    "reconcile": _classified_progress_source(
                        "wechat_official_accounts",
                        _missing_progress_operation(
                            "wechat_official_accounts",
                            "authoritative reconciliation",
                        ),
                    ),
                }]
                ],
                blocker_sender=_sender,
                allow_early_start=True,
                automation_slot_start=(datetime.fromisoformat(
                    os.environ["XIAOCAO_AUTOMATION_HOUR_START_AT"]
                ) if os.environ.get("XIAOCAO_AUTOMATION_HOUR_START_AT") else None),
                automation_acquired_at=(datetime.fromisoformat(
                    os.environ["XIAOCAO_AUTOMATION_ACQUIRED_AT"]
                ) if os.environ.get("XIAOCAO_AUTOMATION_ACQUIRED_AT") else None),
            )
            result, exit_code = _local_capture_outcome(result)
            if _completion_journal is not None:
                _completion_journal.phase_returned("source_sweep")
            if not result.get("silent"):
                _print(result)
            follow_result = _follow_cloud_handoff(runtime, result, coordinator=service)
            if follow_result is not None:
                _print(follow_result)
            if result.get("status") != "outside_window":
                try:
                    catalogue = _capture_catalogue_queue(runtime, service, slot=str(result.get("slot") or ""))
                except SourceExecutionBusy:
                    catalogue = {"status": "waiting", "code": "xiaocao_source_busy"}
                if _completion_journal is not None:
                    _completion_journal.observe({"xiaocao_catalogue": catalogue})
                    _completion_journal.phase_returned("catalogue")
                if catalogue.get("status") not in {"no_update", "disabled"}:
                    _print({"xiaocao_catalogue": catalogue})
                if catalogue.get("status") == "waiting":
                    exit_code = max(exit_code, 2)
            # This entry owns only Xiaocao and its official-account handoffs.
            # An installed shared descriptor is not authorization to run the
            # paused Liuguan catalogue, ASR worker, or global backend cleanup.
            return exit_code
    if args.command == "capture-xiaocao-item":
        from xiaocao.kol.human_playback import human_capture_network_owner
        with human_capture_network_owner(args.xiaocao_wechat_output_dir.parent / "native_share_bridge.json"):
            if args.xiaocao_catalogue_media:
                runtime = DailyRuntime.__new__(DailyRuntime)
                runtime.args = args
                with service._source_locked("xiaocao_wechat_live"):
                    try:
                        outcome = runtime.xiaocao_catalogue_media(*args.xiaocao_catalogue_media)
                    except (EnrichmentError, DailyError) as exc:
                        def failure(_surface):
                            raise exc

                        outcome = _classified_narrow_source(
                            "xiaocao_wechat_live", failure,
                        )("xiaocao_wechat_live:source")
                        progress = WriterProgress.from_dict(outcome["writer_progress"])
                        if progress.status == "user_action_required":
                            outcome["notification_sent"] = service.notify_user_action(
                                source="xiaocao_wechat_live",
                                blocker_key=str(progress.details["blocker_identity"]),
                                action=str(progress.details["action"]), blocker_sender=_sender,
                            )
                    _print(outcome)
                return 0 if outcome.get("status") == "media_validated" else 2
            if not args.source_identity:
                raise DailyError(
                    "capture-xiaocao-item requires the manifest identity"
                )
            runtime = DailyRuntime.__new__(DailyRuntime)
            runtime.args = args
            with service._source_locked("xiaocao_wechat_live"):
                narrow = runtime.xiaocao_wechat_narrow_resume
                if args.recorded_terminal_binary:
                    narrow = lambda _surface: runtime.xiaocao_recorded_terminal_repair(
                        args.source_identity, replacement_binary=args.recorded_terminal_binary,
                        replacement_sha256=args.recorded_terminal_sha256)
                result = _classified_narrow_source(
                    "xiaocao_wechat_live", narrow,
                )(f"xiaocao_wechat_live:{args.source_identity}")
                progress = WriterProgress.from_dict(result["writer_progress"])
                service.record_exact_capture_progress("xiaocao_wechat_live", result)
                if progress.status == "user_action_required":
                    result["notification_sent"] = service.notify_user_action(
                        source="xiaocao_wechat_live",
                        blocker_key=str(progress.details["blocker_identity"]),
                        action=str(progress.details["action"]),
                        blocker_sender=_sender,
                    )
                result, exit_code = _local_capture_outcome(result)
                if result.get("status") != "no_update" or result.get("handoff_dispatched"):
                    _print(result)
                follow_result = _follow_cloud_handoff(runtime, result)
                if follow_result is not None:
                    _print(follow_result)
            return exit_code
    if args.command == "cleanup-xiaocao-media":
        runtime = DailyRuntime.__new__(DailyRuntime)
        runtime.args = args
        with service._source_locked("xiaocao_wechat_live"):
            _print(runtime.reconcile_xiaocao_local_media(apply_cleanup=args.apply_media_cleanup))
        return 0
    if args.command == "capture-wechat-official":
        runtime = DailyRuntime.__new__(DailyRuntime)
        runtime.args = args
        with service._source_locked("wechat_official_accounts"):
            result = runtime.wechat_official_local()
            if result.get("status") != "no_update":
                _print(result)
        return 0
    if args.command == "capture-xiaocao-handoff":
        runtime = DailyRuntime.__new__(DailyRuntime)
        runtime.args = args
        with service._source_locked("xiaocao_wechat_live"):
            result = runtime.xiaocao_handoff_local()
            if result.get("status") != "no_update" or result.get(
                "handoff_dispatched"
            ):
                _print(result)
        return 0
    if args.command == "viewpoints":
        runtime = DailyRuntime(args)
        result = _standalone_writer_result(
            "viewpoint_maintenance",
            runtime.viewpoints,
        )
        if result.get("status") != "no_update":
            _print(result)
        return 0
    from xiaocao.kol.preopen_program import startup as start_preopen_program
    preopen_program = start_preopen_program(Path(__file__).resolve().parents[1])
    remote_slot_args = _automation_slot_binding(service._beijing_now())
    runtime = DailyRuntime(args)
    mailbox_result = runtime.mailbox()
    attempted_handoff_ids = frozenset(
        str(value)
        for value in mailbox_result.get("attempted_message_ids", [])
    )
    if mailbox_result.get("attempted_message_ids"):
        _print({"mailbox_drain": mailbox_result})
    result = service.run(
        [
            SourceAdapter(**source).coordinator_entry()
            for source in [
            {
                "name": "lv_text_image",
                "priority": 10,
                "run": _classified_source("lv_text_image", runtime.lv),
                "narrow_resume": _classified_narrow_source(
                    "lv_text_image",
                    getattr(
                        runtime,
                        "lv_narrow_resume",
                        _missing_progress_operation(
                            "lv_text_image", "narrow resume"
                        ),
                    ),
                ),
                "reconcile": _classified_progress_source(
                    "lv_text_image",
                    getattr(
                        runtime,
                        "lv_reconcile",
                        _missing_progress_operation(
                            "lv_text_image", "reconciliation"
                        ),
                    ),
                ),
                "structured_input": _classified_progress_source(
                    "lv_text_image",
                    getattr(
                        runtime,
                        "lv_structured_input",
                        _missing_progress_operation(
                            "lv_text_image", "structured input"
                        ),
                    ),
                ),
            },
            {
                "name": "subscription_video",
                "priority": 20,
                "run": _classified_source(
                    "subscription_video", runtime.videos
                ),
                "narrow_resume": _classified_narrow_source(
                    "subscription_video",
                    getattr(
                        runtime,
                        "videos_narrow_resume",
                        _missing_progress_operation(
                            "subscription_video", "narrow resume"
                        ),
                    ),
                ),
                "reconcile": _classified_progress_source(
                    "subscription_video",
                    getattr(
                        runtime,
                        "videos_reconcile",
                        _missing_progress_operation(
                            "subscription_video", "reconciliation"
                        ),
                    ),
                ),
                "structured_input": _classified_progress_source(
                    "subscription_video",
                    getattr(
                        runtime,
                        "videos_structured_input",
                        _missing_progress_operation(
                            "subscription_video", "structured input"
                        ),
                    ),
                ),
            },
            {
                "name": "wechat_official_accounts",
                "priority": 25,
                "run": _classified_source(
                    "wechat_official_accounts",
                    lambda: runtime.wechat_official(
                        exclude_handoff_ids=attempted_handoff_ids
                    ),
                ),
                "narrow_resume": _classified_narrow_source(
                    "wechat_official_accounts",
                    lambda surface: runtime.wechat_official_narrow_resume(
                        surface,
                        exclude_handoff_ids=attempted_handoff_ids,
                    ),
                ),
                "reconcile": _classified_progress_source(
                    "wechat_official_accounts",
                    lambda progress: runtime.wechat_official_reconcile(
                        progress,
                        exclude_handoff_ids=attempted_handoff_ids,
                    ),
                ),
                "structured_input": _classified_progress_source(
                    "wechat_official_accounts",
                    lambda progress: runtime.wechat_official_structured_input(
                        progress,
                        exclude_handoff_ids=attempted_handoff_ids,
                    ),
                ),
            },
            {
                "name": "xiaocao_handoff",
                "priority": 30,
                "run": _classified_source(
                    "xiaocao_handoff",
                    lambda: runtime.xiaocao(
                        exclude_handoff_ids=attempted_handoff_ids
                    ),
                ),
                "narrow_resume": _classified_narrow_source(
                    "xiaocao_handoff",
                    lambda surface: runtime.xiaocao_narrow_resume(
                        surface,
                        exclude_handoff_ids=attempted_handoff_ids,
                    ),
                ),
                "reconcile": _classified_progress_source(
                    "xiaocao_handoff",
                    lambda progress: runtime.xiaocao_reconcile(
                        progress,
                        exclude_handoff_ids=attempted_handoff_ids,
                    ),
                ),
                "structured_input": _classified_progress_source(
                    "xiaocao_handoff",
                    lambda progress: runtime.xiaocao_structured_input(
                        progress,
                        exclude_handoff_ids=attempted_handoff_ids,
                    ),
                ),
            },
            {
                "name": "viewpoint_maintenance",
                "priority": 40,
                "run": _classified_source(
                    "viewpoint_maintenance", runtime.viewpoints
                ),
                "narrow_resume": _classified_narrow_source(
                    "viewpoint_maintenance",
                    lambda surface: _adapter_scope_resume(
                        "viewpoint_maintenance",
                        surface,
                        runtime.viewpoints,
                    ),
                ),
                "reconcile": _classified_progress_source(
                    "viewpoint_maintenance",
                    getattr(
                        runtime,
                        "viewpoints_reconcile",
                        _missing_progress_operation(
                            "viewpoint_maintenance", "reconciliation"
                        ),
                    ),
                ),
            },
        ]
        ],
        blocker_sender=_sender,
        **remote_slot_args,
    )
    if result.get("ledger_available") is False:
        _print(result)
        if preopen_program is not None:
            preparation=preopen_program.finish()
            if preparation['status'] not in {'accepted','reused'}:return 2
        return 0
    result["latest_lv_video_goal"] = _latest_lv_video_goal(
        args.video_output_dir,
        service.events(),
    )
    if not result.get("silent"):
        _print(result)
    if preopen_program is not None:
        preparation = preopen_program.finish()
        if preparation['status'] not in {'accepted','reused'}:
            return 2  # Source effects remain exact; missing preparation is separate failure.
    return 0


def main() -> int:
    global _completion_journal
    session = os.environ.get("CODEX_THREAD_ID")
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if session and command in LOCAL_COMMANDS:
        journal = CaptureCompletionJournal(Path(__file__).resolve().parents[1], session)
        if (os.environ.get("CODEX_AUTOMATION_ID") == AUTOMATION_ID or journal.path.exists()):
            # The hour gate sets its child's environment, not later shells.
            # Only this exact session's existing local binding permits a resume.
            _completion_journal = journal
    try:
        result = _main()
    except SourceExecutionBusy:
        if _completion_journal is not None:
            _completion_journal.finish(0, disposition="source_busy")
        raise
    except SystemExit as exc:
        if _completion_journal is not None:
            _completion_journal.finish(exc.code if isinstance(exc.code, int) else 2,
                                       disposition="exception" if exc.code else "returned")
        raise
    except BaseException:
        if _completion_journal is not None:
            _completion_journal.finish(2, disposition="exception")
        raise
    else:
        if _completion_journal is not None:
            _completion_journal.finish(result)
        return result
    finally:
        _completion_journal = None


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SourceExecutionBusy as exc:
        print(json.dumps(exc.diagnostic(), ensure_ascii=False))
        raise SystemExit(0) from exc
    except (DailyError, EnrichmentError, ProgressContractError) as exc:
        print(
            json.dumps(
                {"status": "failed", "error": str(exc)},
                ensure_ascii=False,
            )
        )
        raise SystemExit(2) from exc
