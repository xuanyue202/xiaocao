"""Resumable Xiaocao live capture-to-decisions orchestration.

The broadband phase owns the sniffer, compressed media validation, proxy
cleanup, and any large upload.  Once the exact cloud video is ready, this
module publishes a lightweight handoff; later coordinator runs use only that
handoff and the Netdisk job ledger.
"""

from __future__ import annotations

from .enrichment_types import compressed_media_name

import hashlib
import json
import os
import re
import signal
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .capture import (
    CaptureJobStore,
    FAILED_DOWNLOAD_STATUSES,
    InvalidSourcePage,
    SnifferClient,
    SnifferError,
    bind_recorded_media_url,
    canonical_xiaoetong_source,
    resolve_candidate,
)
from ._shared import DecisionError
from .claim_coverage import (
    build_claim_extraction_request,
    validate_claim_coverage,
)
from .author_profiles import semantic_author_profile
from .enrichment_types import EnrichmentDiagnosticError, EnrichmentError
from .netdisk_enrichment import NetdiskEnrichmentService
from .media_integrity import finite_duration_matches
from .semantic_bundle import read_validated_bundle, validate_receipt_bindings


DEFAULT_CAPTURE_LEDGER = Path("output/live/kol_capture_jobs.jsonl")
DEFAULT_OUTPUT = Path("output/live/kol_xiaocao_live")
DEFAULT_NETDISK_OUTPUT = Path("output/live/kol_netdisk_enrichment")
DEFAULT_DECISION_OUTPUT = Path("output/live/kol_intelligence")
DEFAULT_DAILY_OUTPUT = Path("output/live/kol_daily")


def _default_sniffer_binary(repo_root: Path | str | None = None) -> Path:
    """Resolve the capture adapter beside the active Xiaocao checkout."""
    root = (
        Path(repo_root).expanduser().resolve()
        if repo_root is not None
        else Path(__file__).resolve().parents[3]
    )
    return root.parent / "wx_channels_download" / "wx_video_download_macos_arm64"


DEFAULT_SNIFFER_BINARY = _default_sniffer_binary()


def _process_executable_path(pid: int) -> str | None:
    """Verify one candidate's executable, never trust a matching argv basename."""
    try:
        if sys.platform == "darwin":
            import ctypes

            library = ctypes.CDLL("/usr/lib/libproc.dylib")
            query = library.proc_pidpath
            query.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            query.restype = ctypes.c_int
            buffer = ctypes.create_string_buffer(4096)
            if query(pid, buffer, len(buffer)) > 0:
                return os.fsdecode(buffer.value)
        elif sys.platform.startswith("linux"):
            return os.readlink(f"/proc/{pid}/exe")
    except (OSError, AttributeError, ValueError):
        pass
    return None


def capture_runtime_environment() -> dict[str, str]:
    """Keep inherited tool precedence and add installed macOS CLI locations.

    Desktop agents need not run a login shell. This affects child processes,
    never the user's shell profile, system environment or account settings.
    """
    environment = dict(os.environ)
    paths = [part for part in environment.get("PATH", os.defpath).split(os.pathsep) if part]
    for directory in ("/opt/homebrew/bin", "/usr/local/bin"):
        if Path(directory).is_dir() and directory not in paths:
            paths.append(directory)
    environment["PATH"] = os.pathsep.join(paths)
    return environment


REQUIRED_COVERAGE_ROWS = {
    "todays_market_diagnosis",
    "next_session_playbook",
    "next_several_session_base_case",
    "style_market_cap_regime",
    "market_board_sector_hierarchy",
    "position_risk_budget",
    "named_asset_inventory",
}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_FILE_ID = re.compile(r"^[0-9]{8,32}$")
_TERMINAL_NETDISK = {
    "video_ready",
    "transcript_claimed",
    "transcript_requested",
    "transcript_ready",
    "ai_note_claimed",
    "ai_note_requested",
    "ai_note_ready",
    "transcript_captured",
    "verified",
    "decided",
}


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    with temporary.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def _append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_canonical(value) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _read_json(path: Path | str) -> dict[str, Any]:
    source = Path(path).expanduser().resolve()
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EnrichmentError(f"invalid JSON evidence: {source}") from exc
    if not isinstance(value, dict):
        raise EnrichmentError("JSON evidence must be an object")
    return value


def _read_jsonl(path: Path | str) -> list[dict[str, Any]]:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        source.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EnrichmentError(
                f"invalid JSONL evidence at {source}:{line_number}"
            ) from exc
        if not isinstance(value, dict):
            raise EnrichmentError(
                f"invalid JSONL evidence at {source}:{line_number}"
            )
        rows.append(value)
    return rows


def validate_cleanup_evidence(value: dict[str, Any]) -> None:
    proxy = value.get("proxy_flags")
    listeners = value.get("listeners")
    if (
        value.get("process_gone") is not True
        or value.get("api_status_unavailable") is not True
        or not isinstance(listeners, dict)
        or listeners.get("2022") is not False
        or listeners.get("2023") is not False
        or not isinstance(proxy, dict)
        or (value.get("capture_proxy_detached") is not True and any(
            int(proxy.get(name, -1)) != 0
            for name in (
                "HTTPEnable",
                "HTTPSEnable",
                "ProxyAutoConfigEnable",
                "SOCKSEnable",
            )
        ))
        or not str(value.get("observed_at") or "").strip()
    ):
        raise EnrichmentError("capture cleanup proof is incomplete")


def _evidence_time(value: Any, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise EnrichmentError(f"invalid evidence timestamp: {field}") from exc
    if parsed.tzinfo is None:
        raise EnrichmentError(f"evidence timestamp has no timezone: {field}")
    return parsed


def catalogue_handoff_source(handoff: dict[str, Any]) -> dict[str, Any] | None:
    """Validate date-only catalogue evidence independently of publication time."""
    if "source_catalogue" not in handoff:
        return None
    from .catalogue_source import validate_catalogue_item
    identity = str(handoff.get("source_subscription_id") or "")
    source = validate_catalogue_item(
        {"identity": identity, "catalogue_source": handoff["source_catalogue"]}, identity,
    )
    if (source is None or "source_published_at" in handoff or "source_message_sha256" in handoff
        or handoff.get("source_time_basis") != "catalogue_observed_at"
        or handoff.get("source_event_date") != source["source_event_date"]
        or handoff.get("source_event_date_precision") != "day"
        or handoff.get("recorded_resource_id") != source["resource_id"]
        or _evidence_time(source["observed_at"], field="source_observed_at")
            > _evidence_time(handoff["published_at"], field="published_at")):
        raise EnrichmentError("handoff catalogue provenance is invalid")
    return source


def source_publication_time(handoff: dict[str, Any]) -> str:
    """Return actual source publication time for legacy decision consumers."""
    if catalogue_handoff_source(handoff) is not None:
        raise EnrichmentError("catalogue recording has no evidence of its publication time")
    source_time = handoff.get("source_published_at")
    if source_time is None:
        if handoff.get("source_event_date") is not None:
            raise EnrichmentError("source event date lacks source publication evidence")
        # Preserve immutable legacy capsules; corrections need independent evidence.
        return str(handoff["published_at"])
    parsed = _evidence_time(source_time, field="source_published_at")
    event_date = parsed.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
    if handoff.get("source_event_date") != event_date:
        raise EnrichmentError("source event date conflicts with original publication evidence")
    if parsed > _evidence_time(handoff["published_at"], field="published_at"):
        raise EnrichmentError("source publication postdates handoff publication")
    return str(source_time)


def validate_coverage_matrix(
    item: dict[str, Any],
    *,
    evidence_text: str,
) -> None:
    coverage = item.get("trade_information_coverage")
    if not isinstance(coverage, dict) or set(coverage) != REQUIRED_COVERAGE_ROWS:
        raise EnrichmentError("Ticket 03 trade-information coverage is incomplete")
    for name in sorted(REQUIRED_COVERAGE_ROWS):
        row = coverage.get(name)
        if not isinstance(row, dict) or row.get("status") not in {
            "present",
            "absent",
        }:
            raise EnrichmentError(f"Ticket 03 coverage row is invalid: {name}")
        if row["status"] == "absent":
            if not str(row.get("reason") or "").strip():
                raise EnrichmentError(
                    f"Ticket 03 absent coverage row needs a reason: {name}"
                )
            continue
        quotes = row.get("evidence_quotes")
        if (
            not isinstance(quotes, list)
            or not quotes
            or any(
                not isinstance(quote, str)
                or not quote.strip()
                or quote not in evidence_text
                for quote in quotes
            )
        ):
            raise EnrichmentError(
                f"Ticket 03 coverage quotes are not evidence-bound: {name}"
            )
        for field in ("reader_meaning", "horizon", "triggers", "falsifiers"):
            field_value = row.get(field)
            if field in {"triggers", "falsifiers"}:
                valid = (
                    isinstance(field_value, list)
                    and bool(field_value)
                    and all(
                        isinstance(entry, str) and entry.strip()
                        for entry in field_value
                    )
                )
            else:
                valid = isinstance(field_value, str) and bool(field_value.strip())
            if not valid:
                raise EnrichmentError(
                    f"Ticket 03 coverage row needs {field}: {name}"
                )
    inventory = coverage["named_asset_inventory"].get("assets")
    if not isinstance(inventory, list):
        raise EnrichmentError("Ticket 03 named-asset inventory must be a list")
    for asset in inventory:
        if not isinstance(asset, dict) or any(
            not str(asset.get(field) or "").strip()
            for field in ("surface_form", "role", "resolution_status")
        ):
            raise EnrichmentError("Ticket 03 named-asset row is invalid")
        if asset["resolution_status"] == "resolved":
            if any(
                not str(asset.get(field) or "").strip()
                for field in ("official_name", "market")
            ):
                raise EnrichmentError(
                    "Ticket 03 resolved asset needs official name and market"
                )
        elif not str(asset.get("exclusion_reason") or "").strip():
            raise EnrichmentError(
                "Ticket 03 unresolved asset needs an exclusion reason"
            )


def validate_decision_bundle(
    bundle_path: Path | str,
    *,
    transcript_path: Path,
    transcript_sha256: str,
    handoff_id: str | None = None,
    source_identity: str | None = None,
    source_version_key: str | None = None,
    media_identity: str | None = None,
) -> dict[str, Any]:
    bundle = _read_json(bundle_path)
    if bundle.get("schema_version") == 2:
        receipt, canonical_bundle = read_validated_bundle(bundle_path)
        validate_receipt_bindings(
            receipt,
            {
                "transcript_sha256": transcript_sha256,
                "handoff_id": handoff_id,
                "source_identity": source_identity,
                "source_version_key": source_version_key,
                "media_identity": media_identity,
            },
        )
        item = canonical_bundle["items"][0]
        if Path(str(item.get("evidence_path") or "")).expanduser().resolve() != (
            transcript_path.resolve()
        ):
            raise EnrichmentError(
                "Ticket 03 validated bundle uses the wrong transcript"
            )
        return canonical_bundle
    items = bundle.get("items")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise EnrichmentError("Ticket 03 requires exactly one decision item")
    item = items[0]
    if item.get("decision_status") not in {
        "actionable_signal",
        "no_actionable_signal",
    }:
        raise EnrichmentError("Ticket 03 decision_status is invalid")
    if item.get("knowledge_status") not in {
        "reusable_knowledge",
        "no_reusable_knowledge",
    }:
        raise EnrichmentError("Ticket 03 knowledge_status is invalid")
    if not str(item.get("knowledge_reason") or "").strip():
        raise EnrichmentError("Ticket 03 knowledge branch needs a reason")
    if Path(str(item.get("evidence_path") or "")).expanduser().resolve() != (
        transcript_path.resolve()
    ):
        raise EnrichmentError("Ticket 03 bundle uses the wrong transcript")
    if str(item.get("evidence_sha256") or transcript_sha256) != transcript_sha256:
        raise EnrichmentError("Ticket 03 bundle transcript hash does not match")
    evidence_text = transcript_path.read_text(encoding="utf-8")
    validate_coverage_matrix(item, evidence_text=evidence_text)
    try:
        validate_claim_coverage(
            item,
            evidence_text=evidence_text,
            evidence_sha256=transcript_sha256,
        )
    except DecisionError as exc:
        raise EnrichmentError(
            "Ticket 03 investment-claim coverage is incomplete"
        ) from exc
    if not isinstance(item.get("market_outlook"), dict):
        raise EnrichmentError("Ticket 03 market-level conclusion is missing")
    book = item.get("book_kol_us")
    if (
        not isinstance(book, dict)
        or book.get("decision") not in {"trade", "no_trade"}
        or (
            book.get("decision") == "no_trade"
            and not str(book.get("reason") or "").strip()
        )
    ):
        raise EnrichmentError("Ticket 03 Book KOL-US result is incomplete")
    return bundle


def _legal_household_terminal(value: Any) -> bool:
    if not isinstance(value, dict) or not _SHA256.fullmatch(
        str(value.get("idempotency_key") or "")
    ):
        return False
    if value.get("status") == "delivered":
        return True
    return value.get("status") == "suppressed" and bool(
        str(value.get("reason") or "").strip()
    )


def _validate_daily_publication_terminal(
    result_item: dict[str, Any],
    *,
    household_status: str,
) -> dict[str, Any]:
    terminal = result_item.get("daily_terminal")
    if not isinstance(terminal, dict):
        raise EnrichmentError("Ticket 03 gray publication terminal is missing")
    report = terminal.get("gray_report")
    alert = terminal.get("alert")
    if (
        not isinstance(report, dict)
        or report.get("status") != "published"
        or not str(report.get("detail_url") or "").strip()
        or not str(report.get("receipt") or "").strip()
        or not isinstance(alert, dict)
    ):
        raise EnrichmentError("Ticket 03 gray publication receipt is incomplete")
    if household_status == "suppressed":
        if (
            alert.get("status") != "not_eligible"
            or not str(alert.get("reason") or "").strip()
        ):
            raise EnrichmentError(
                "Ticket 03 historical no-alert terminal is incomplete"
            )
    elif alert.get("status") != "delivered":
        raise EnrichmentError("Ticket 03 reminder delivery terminal is incomplete")
    return report


class XiaocaoLiveService:
    """One status surface for the broadband and coordinator phases."""

    def __init__(
        self,
        output_dir: Path | str = DEFAULT_OUTPUT,
        *,
        capture_ledger: Path | str = DEFAULT_CAPTURE_LEDGER,
        netdisk_output: Path | str = DEFAULT_NETDISK_OUTPUT,
        decision_output: Path | str = DEFAULT_DECISION_OUTPUT,
        daily_output: Path | str = DEFAULT_DAILY_OUTPUT,
        sniffer_binary: Path | str = DEFAULT_SNIFFER_BINARY,
        sniffer_client: SnifferClient | None = None,
        netdisk_service: NetdiskEnrichmentService | None = None,
        publication_client: Any | None = None,
        popen: Callable[..., Any] = subprocess.Popen,
        runner: Callable[..., Any] = subprocess.run,
        clock: Callable[[], datetime] = _now,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.events_path = self.output_dir / "events.jsonl"
        self.capture_store = CaptureJobStore(capture_ledger)
        self.netdisk = netdisk_service or NetdiskEnrichmentService(
            netdisk_output,
            use_opencli_upload_template=True,
        )
        self.decision_output = Path(decision_output).expanduser().resolve()
        self.daily_output = Path(daily_output).expanduser().resolve()
        self._publication_client = publication_client
        self.sniffer_binary = Path(sniffer_binary).expanduser().resolve()
        self.sniffer = sniffer_client or SnifferClient()
        self._popen = popen
        self._runner = runner
        self._clock = clock
        self._sleep = sleep

    @staticmethod
    def _has_daily_terminal(state: dict[str, Any]) -> bool:
        result_path = Path(
            str(state.get("decision_result_path") or "")
        ).expanduser().resolve()
        if not result_path.is_file():
            return False
        try:
            result = _read_json(result_path)
        except EnrichmentError:
            return False
        items = result.get("items")
        return bool(
            isinstance(items, list)
            and items
            and isinstance(items[0], dict)
            and isinstance(items[0].get("daily_terminal"), dict)
        )

    def _daily_publication_pipeline(
        self,
        handoff: dict[str, Any],
        state: dict[str, Any],
    ) -> Any:
        """Build the report-first Ticket 07 wrapper for one imported handoff."""
        from .daily import DailyPublicationContext, DailyPublicationPipeline
        from .decisions import DecisionPipeline
        from .household import LiangHuiMcpClient
        from .publication import PublicationLedger

        client = self._publication_client
        if client is None:
            client = LiangHuiMcpClient.from_config()
            self._publication_client = client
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
        delegate = DecisionPipeline(
            self.decision_output,
            household_context_loader=client.load_context,
        )
        return DailyPublicationPipeline(
            delegate,
            ledger=PublicationLedger(self.daily_output / "publications"),
            client=client,
            context=context,
        )

    def _publication_reconciliation_bundle(
        self,
        bundle_path: Path,
        *,
        state: dict[str, Any],
    ) -> Path:
        """Derive a no-resend bundle after a legacy bare notification escaped."""
        bundle = _read_json(bundle_path)
        items = bundle.get("items")
        if (
            not isinstance(items, list)
            or len(items) != 1
            or not isinstance(items[0], dict)
        ):
            raise EnrichmentError("Ticket 03 reconciliation bundle is invalid")
        item = items[0]
        content = item.get("content_value")
        household = state.get("household_notification")
        if (
            not isinstance(content, dict)
            or content.get("status") != "promoted"
            or content.get("tier") != "alert_eligible"
            or not isinstance(household, dict)
            or household.get("status") != "delivered"
        ):
            return bundle_path
        prior_key = str(household.get("idempotency_key") or "")
        if not _SHA256.fullmatch(prior_key):
            raise EnrichmentError(
                "Ticket 03 prior notification identity is invalid"
            )
        source_bundle_sha256 = _sha256_file(bundle_path)
        content = dict(content)
        content.pop("alert_basis", None)
        content["tier"] = "report_only"
        content["no_alert_reason"] = (
            "该条为缺失灰常亮终态的历史对账；此前家庭通知已完成，"
            "无法证明任一收件人缺失，因此按合约禁止补发稳定链接提醒。"
        )
        item["content_value"] = content
        item["notification_revision"] = (
            "post-handoff-publication-reconciliation-v1-" + prior_key[:16]
        )
        bundle["post_handoff_publication_reconciliation"] = {
            "schema_version": 1,
            "source_bundle_sha256": source_bundle_sha256,
            "prior_notification_idempotency_key": prior_key,
            "policy": "publish_report_without_duplicate_reminder",
        }
        artifact_dir = Path(
            str(state.get("decision_result_path") or "")
        ).expanduser().resolve().parent
        derived_path = (
            artifact_dir
            / "decision_bundle.post-handoff-publication-reconciliation.json"
        )
        _atomic_json(derived_path, bundle)
        return derived_path

    def _append(self, event: str, **fields: Any) -> dict[str, Any]:
        row = {
            "schema_version": 1,
            "event": event,
            "updated_at": self._clock().isoformat(timespec="seconds"),
            **fields,
        }
        _append_jsonl(self.events_path, row)
        return row

    def events(self) -> list[dict[str, Any]]:
        if not self.events_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                rows.append(value)
        return rows

    def import_handoff_capsule(self, capsule: dict[str, Any]) -> dict[str, Any]:
        """Import one portable cloud-ready job without trusting local paths."""
        if not isinstance(capsule, dict) or capsule.get("schema_version") != 2:
            raise EnrichmentError("remote handoff capsule schema is invalid")
        expected_handoff_sha256 = str(capsule.get("handoff_sha256") or "")
        unsigned = dict(capsule)
        unsigned.pop("handoff_sha256", None)
        if (
            not _SHA256.fullmatch(expected_handoff_sha256)
            or _sha256_text(_canonical(unsigned)) != expected_handoff_sha256
        ):
            raise EnrichmentError("remote handoff capsule hash is invalid")
        if catalogue_handoff_source(capsule) is None:
            source_publication_time(capsule)
        handoff_id = str(capsule.get("handoff_id") or "")
        capture_job_id = str(capsule.get("capture_job_id") or "")
        media_sha256 = str(capsule.get("media_sha256") or "")
        media_basename = str(capsule.get("media_basename") or "")
        job_id = str(capsule.get("netdisk_job_id") or "")
        netdisk_path = f"/课程/自己的课/小草/{media_basename}"
        if (
            capsule.get("source") != "xiaocao"
            or capsule.get("author") != "小草"
            or capsule.get("provider") != "baidu_consumer_page"
            or capsule.get("large_payload_local_bytes") != 0
            or not _SHA256.fullmatch(handoff_id)
            or not capture_job_id
            or not _SHA256.fullmatch(media_sha256)
            or not media_basename
            or "/" in media_basename
            or "\\" in media_basename
            or job_id != f"kol-netdisk-{media_sha256[:16]}"
            or capsule.get("cloud_reference") != f"baidu:{netdisk_path}"
        ):
            raise EnrichmentError("remote handoff capsule binding is invalid")
        try:
            media_size_bytes = int(capsule.get("media_size_bytes") or 0)
            media_duration_seconds = float(
                capsule.get("media_duration_seconds") or 0
            )
        except (TypeError, ValueError) as exc:
            raise EnrichmentError(
                "remote handoff capsule media metadata is invalid"
            ) from exc
        if media_size_bytes <= 0 or media_duration_seconds <= 0:
            raise EnrichmentError("remote handoff capsule media metadata is invalid")

        snapshot = capsule.get("netdisk_job_snapshot")
        expected_snapshot_sha256 = str(
            capsule.get("netdisk_job_snapshot_sha256") or ""
        )
        if (
            not isinstance(snapshot, dict)
            or not _SHA256.fullmatch(expected_snapshot_sha256)
            or _sha256_text(_canonical(snapshot)) != expected_snapshot_sha256
        ):
            raise EnrichmentError("remote Netdisk job snapshot hash is invalid")
        forbidden = {
            "video_path",
            "media_path",
            "browser_evidence",
            "browser_liveness",
        }
        if forbidden.intersection(snapshot):
            raise EnrichmentError("remote Netdisk job snapshot is not portable")
        if (
            snapshot.get("schema_version") != 1
            or snapshot.get("status") != "video_ready"
            or snapshot.get("provider") != "baidu_consumer_page"
            or snapshot.get("job_id") != job_id
            or snapshot.get("netdisk_directory") != "/课程/自己的课/小草"
            or snapshot.get("netdisk_path") != netdisk_path
            or snapshot.get("video_basename") != media_basename
            or snapshot.get("video_sha256") != media_sha256
            or snapshot.get("video_sha256_kind") != "content_sha256"
            or snapshot.get("video_size_bytes") != media_size_bytes
            or float(snapshot.get("video_duration_seconds") or 0)
            != media_duration_seconds
            or snapshot.get("source_mode") != "cloud_handoff"
            or snapshot.get("large_payload_local_bytes") != 0
            or snapshot.get("handoff_id") != handoff_id
        ):
            raise EnrichmentError("remote Netdisk job snapshot binding is invalid")

        handoff_path = (
            self.output_dir
            / "imported_handoffs"
            / f"{capture_job_id}.json"
        )
        existing_handoff_event = self._event(
            "cloud_handoff_imported",
            capture_job_id=capture_job_id,
        )
        if existing_handoff_event is not None:
            existing_path = Path(
                str(existing_handoff_event.get("handoff_path") or "")
            ).expanduser().resolve()
            if (
                not existing_path.is_file()
                or _sha256_file(existing_path)
                != existing_handoff_event.get("handoff_file_sha256")
                or _read_json(existing_path) != capsule
            ):
                raise EnrichmentError("remote handoff receipt changed")
        else:
            _atomic_json(handoff_path, capsule)
            self._append(
                "cloud_handoff_imported",
                status="handoff_imported",
                capture_job_id=capture_job_id,
                live_id=str(capsule.get("live_id") or ""),
                media_sha256=media_sha256,
                netdisk_job_id=job_id,
                handoff_id=handoff_id,
                handoff_path=str(handoff_path),
                handoff_self_sha256=expected_handoff_sha256,
                handoff_file_sha256=_sha256_file(handoff_path),
                coordinator_large_payload_local_bytes=0,
                next="remote_coordinator",
            )

        with self.netdisk.store.job_lock(job_id):
            try:
                current = self.netdisk.store.latest(job_id)
            except EnrichmentError as exc:
                if "not found" not in str(exc):
                    raise
                current = None
            if current is not None:
                if (
                    current.get("handoff_id") != handoff_id
                    or current.get("video_sha256") != media_sha256
                    or current.get("netdisk_path") != netdisk_path
                ):
                    raise EnrichmentError(
                        "remote handoff conflicts with the existing Netdisk job"
                    )
                return {**current, "idempotent_replay": True}
            now = self._clock().isoformat(timespec="seconds")
            row = {
                **snapshot,
                "event": "netdisk_remote_handoff_imported",
                "browser_control_blocked": True,
                "imported_at": now,
                "updated_at": now,
            }
            self.netdisk.store.append(row)
            return {**row, "idempotent_replay": False}

    def _imported_handoff(self, capture_job_id: str) -> dict[str, Any] | None:
        event = self._event(
            "cloud_handoff_imported",
            capture_job_id=capture_job_id,
        )
        if event is None:
            return None
        path = Path(str(event.get("handoff_path") or "")).expanduser().resolve()
        if (
            not path.is_file()
            or _sha256_file(path) != event.get("handoff_file_sha256")
        ):
            raise EnrichmentError("remote handoff receipt changed")
        capsule = _read_json(path)
        unsigned = dict(capsule)
        self_hash = str(unsigned.pop("handoff_sha256", ""))
        if (
            capsule.get("capture_job_id") != capture_job_id
            or capsule.get("handoff_id") != event.get("handoff_id")
            or capsule.get("media_sha256") != event.get("media_sha256")
            or capsule.get("netdisk_job_id") != event.get("netdisk_job_id")
            or capsule.get("large_payload_local_bytes") != 0
            or self_hash != event.get("handoff_self_sha256")
            or self_hash != _sha256_text(_canonical(unsigned))
        ):
            raise EnrichmentError("remote handoff receipt binding is invalid")
        return capsule

    def latest(self) -> dict[str, Any] | None:
        return next((row for row in reversed(self.events())
                     if not str(row.get("event")).startswith("local_cloud_media_")), None)

    def _event(
        self,
        name: str,
        *,
        capture_job_id: str | None = None,
        media_sha256: str | None = None,
        media_repair_revision: str | None = None,
    ) -> dict[str, Any] | None:
        return next(
            (
                row
                for row in reversed(self.events())
                if row.get("event") == name
                and (media_sha256 is None or row.get("media_sha256") == media_sha256)
                and (media_repair_revision is None or row.get("media_repair_revision") == media_repair_revision)
                and (
                    capture_job_id is None
                    or row.get("capture_job_id") == capture_job_id
                )
            ),
            None,
        )

    def status(self) -> dict[str, Any]:
        current = self.latest()
        if current is None:
            return {"status": "not_started", "next": "run"}
        surface = {
            key: current[key]
            for key in (
                "event",
                "status",
                "capture_job_id",
                "live_id",
                "media_sha256",
                "netdisk_job_id",
                "transcript_sha256",
                "decision_result_sha256",
                "next",
                "updated_at",
            )
            if key in current
        }
        capture_job_id = str(current.get("capture_job_id") or "")
        if (
            capture_job_id
            and current.get("event") == "capture_armed"
        ):
            capture = self.capture_store.latest(capture_job_id)
            if capture is not None:
                surface["event"] = str(capture.get("event") or surface["event"])
                surface["status"] = str(capture.get("status") or surface["status"])
                surface["updated_at"] = str(
                    capture.get("updated_at") or surface["updated_at"]
                )
                if capture.get("candidate"):
                    surface["live_id"] = str(
                        (capture["candidate"] or {}).get("live_id") or ""
                    )
                if capture.get("media_path"):
                    surface["media_path"] = str(capture["media_path"])
                surface["next"] = (
                    "rerun"
                    if surface["status"] != "awaiting_capture"
                    else "user_playback"
                )
        return surface

    def _sniffer_pids(self) -> list[int]:
        if not self.sniffer_binary.is_file():
            return []
        result = self._runner(
            ["ps", "-ax", "-o", "pid=,command="],
            check=True,
            capture_output=True,
            text=True,
            errors="replace",
        )
        expected = str(self.sniffer_binary)
        pids = []
        for line in result.stdout.splitlines():
            pieces = line.strip().split(maxsplit=1)
            if len(pieces) != 2:
                continue
            arguments = pieces[1].split()
            if not arguments or Path(arguments[0]).name != self.sniffer_binary.name:
                continue
            pid = int(pieces[0])
            if arguments[0] != expected:
                actual = _process_executable_path(pid)
                if actual is None or Path(actual).resolve() != self.sniffer_binary.resolve():
                    continue
            if arguments[1:] == ["__proxy-guard"]:
                continue
            pids.append(pid)
        return pids

    def _confirm_sniffer_stable(
        self,
        *,
        expected_pid: int,
    ) -> dict[str, Any] | None:
        """Reject the API's brief pre-proxy window as a healthy startup."""
        self._sleep(1.0)
        if self._sniffer_pids() != [expected_pid]:
            return None
        try:
            return self.sniffer.status()
        except SnifferError:
            return None

    def start(
        self,
        *,
        page_url: str | None = None,
        media_file_id: str | None = None,
    ) -> dict[str, Any]:
        """Start or reconcile the sniffer, arm baseline, and emit one prompt."""
        expected_source: dict[str, str] | None = None
        expected_media_file_id = str(media_file_id or "").strip()
        if page_url:
            try:
                expected_source = canonical_xiaoetong_source(page_url)
            except InvalidSourcePage as exc:
                raise EnrichmentError(str(exc)) from exc
        resource_id = str(
            (expected_source or {}).get("source_resource_id") or ""
        )
        recorded_video = resource_id.startswith("v_")
        if (
            (
                recorded_video
                and not _MEDIA_FILE_ID.fullmatch(expected_media_file_id)
            )
            or (not recorded_video and expected_media_file_id)
        ):
            raise EnrichmentError("recorded media file binding is invalid")
        armed = self._event("capture_armed")
        if armed is not None:
            if expected_source is not None:
                armed_identity = str(armed.get("source_identity") or "")
                if armed_identity != expected_source["source_identity"]:
                    raise EnrichmentError(
                        "active capture is bound to another Xiaoetong page"
                    )
                if (
                    str(armed.get("media_file_id") or "")
                    != expected_media_file_id
                ):
                    raise EnrichmentError(
                        "active capture changed its recorded media binding"
                    )
            pids = self._sniffer_pids()
            status_error = None
            try:
                sniffer_status = self.sniffer.status()
            except SnifferError as exc:
                status_error = exc
                sniffer_status = None
            if len(pids) > 1:
                raise EnrichmentError("multiple exact sniffer processes are running")
            if not pids and sniffer_status is None:
                if not self.sniffer_binary.is_file():
                    raise EnrichmentError(
                        f"sniffer binary not found: {self.sniffer_binary}"
                    )
                process = self._popen(
                    [str(self.sniffer_binary), "--xiaoetong-only"],
                    cwd=str(self.sniffer_binary.parent),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env=capture_runtime_environment(),
                )
                pids = [int(process.pid)]
                for _ in range(50):
                    try:
                        sniffer_status = self.sniffer.status()
                        break
                    except SnifferError:
                        self._sleep(0.1)
                if sniffer_status is not None:
                    sniffer_status = self._confirm_sniffer_stable(
                        expected_pid=pids[0]
                    )
                if len(pids) != 1 or sniffer_status is None:
                    raise EnrichmentError("sniffer did not resume healthy")
                self._append(
                    "sniffer_resumed",
                    status="healthy",
                    capture_job_id=armed["capture_job_id"],
                    process_pid=pids[0],
                    executable=str(self.sniffer_binary),
                    sniffer_version=str(sniffer_status.get("version") or ""),
                    baseline_sha256=armed["baseline_sha256"],
                    prompt_replayed=False,
                )
            elif len(pids) != 1 or sniffer_status is None:
                if len(pids) == 1 and isinstance(getattr(status_error, "__cause__", None), OSError):
                    raise EnrichmentDiagnosticError(
                        "sniffer status transport temporarily unavailable",
                        category="transport_error", code="sniffer_status_transport_pending",
                        stage="compressed_capture",
                    ) from None
                raise EnrichmentError("sniffer process/API health is inconsistent")
            else:
                previous = next((row for row in reversed(self.events())
                    if row.get("event") in {"sniffer_started", "sniffer_resumed"}), {})
                if previous.get("process_pid") != pids[0]:
                    # The other local source may have restarted the singleton.
                    # Adopt only the verified executable and retain this capture.
                    sniffer_status = self._confirm_sniffer_stable(expected_pid=pids[0])
                    if sniffer_status is None:
                        raise EnrichmentError("shared sniffer did not remain healthy")
                    self._append(
                        "sniffer_resumed", status="healthy",
                        capture_job_id=armed["capture_job_id"], process_pid=pids[0],
                        executable=str(self.sniffer_binary),
                        sniffer_version=str(sniffer_status.get("version") or ""),
                        baseline_sha256=armed["baseline_sha256"],
                        prompt_replayed=False, process_reused=True,
                    )
            return {
                **armed,
                "process_pid": pids[0],
                "idempotent_replay": True,
                "prompt": None,
            }
        if not self.sniffer_binary.is_file():
            raise EnrichmentError(f"sniffer binary not found: {self.sniffer_binary}")
        claim = self._event("sniffer_start_claimed")
        if claim is None:
            claim = self._append(
                "sniffer_start_claimed",
                status="starting",
                idempotency_key=_sha256_text(f"start:{self.sniffer_binary}"),
                executable=str(self.sniffer_binary),
            )
        pids = self._sniffer_pids()
        try:
            sniffer_status = self.sniffer.status()
        except SnifferError:
            sniffer_status = None
        if len(pids) > 1:
            raise EnrichmentError("multiple exact sniffer processes are running")
        if not pids and sniffer_status is None:
            process = self._popen(
                [str(self.sniffer_binary), "--xiaoetong-only"],
                cwd=str(self.sniffer_binary.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=capture_runtime_environment(),
            )
            pids = [int(process.pid)]
            for _ in range(50):
                try:
                    sniffer_status = self.sniffer.status()
                    break
                except SnifferError:
                    self._sleep(0.1)
            if sniffer_status is not None:
                sniffer_status = self._confirm_sniffer_stable(
                    expected_pid=pids[0]
                )
        if len(pids) != 1 or sniffer_status is None:
            raise EnrichmentError("sniffer did not become healthy")
        receipt = self._append(
            "sniffer_started",
            status="healthy",
            process_pid=pids[0],
            executable=str(self.sniffer_binary),
            sniffer_version=str(sniffer_status.get("version") or ""),
            start_claim_idempotency_key=claim["idempotency_key"],
        )
        try:
            baseline_candidates = self.sniffer.candidates()
            source_job: dict[str, str] | None = None
            if page_url and not recorded_video:
                source_job = self.sniffer.arm_xiaoetong_source(page_url)
        except SnifferError as exc:
            raise EnrichmentError("Xiaocao sniffer baseline is unavailable") from exc
        capture = self.capture_store.arm(
            baseline_candidates,
            sniffer_status=sniffer_status,
            expected_source=expected_source,
            expected_media_file_id=(
                expected_media_file_id if recorded_video else None
            ),
            source_job_id=(source_job or {}).get("id"),
        )
        prompt_id = _sha256_text(f"prompt:{capture['job_id']}")
        source_fields: dict[str, str] = {}
        if expected_source is not None:
            source_fields = {
                "source_identity": expected_source["source_identity"],
                "source_resource_id": expected_source["source_resource_id"],
            }
            if source_job is not None:
                source_fields["source_job_id"] = source_job["id"]
            if recorded_video:
                source_fields["media_file_id"] = expected_media_file_id
        armed = self._append(
            "capture_armed",
            status="awaiting_capture",
            capture_job_id=capture["job_id"],
            baseline_count=len(capture.get("baseline_candidate_keys") or []),
            baseline_sha256=_sha256_text(
                _canonical(capture.get("baseline_candidate_keys") or [])
            ),
            process_pid=receipt["process_pid"],
            prompt_id=prompt_id,
            next="user_playback",
            **source_fields,
        )
        prompt = (
            "请在已登录浏览器刷新或播放这个小鹅通页面；"
            "播放器开始请求视频后即可，无需持续播放或等待。"
            if expected_source is not None
            else (
                "请现在打开企业微信里的“小草”目标卡片，必要时输入密码；"
                "目标播放器一弹出即可，无需持续播放或等待。"
            )
        )
        return {
            **armed,
            "idempotent_replay": False,
            "prompt": prompt,
        }

    @staticmethod
    def _matching_tasks(
        capture: dict[str, Any],
        tasks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        candidate = capture.get("candidate") or {}
        expected_live = str(candidate.get("live_id") or "")
        expected_capture = str(candidate.get("id") or "")
        matches = []
        for task in tasks:
            meta = task.get("meta") or {}
            req = meta.get("req") or {}
            labels = meta.get("labels") or req.get("labels") or {}
            if (
                str(labels.get("live_id") or "") == expected_live
                and expected_capture
                and (
                    str(labels.get("capture_id") or "") == expected_capture
                    or (not labels.get("capture_id") and capture.get("source_job_id")
                        and capture.get("source_task_id")
                        and str(task.get("id") or "") == capture.get("source_task_id"))
                )
                and str(labels.get("type") or "") == "live_capture"
                and str(labels.get("compress") or "").lower() == "true"
            ):
                matches.append(task)
        return matches

    def repair_misbound_prior_download(
        self, capture_job_id: str, *, old_task_id: str, candidate_id: str,
    ) -> dict[str, Any]:
        """Correct one wrong prior task while holding the ordinary source slot."""
        from .daily import DailyCoordinator

        coordinator = DailyCoordinator(self.daily_output)
        with coordinator._source_locked("xiaocao_wechat_live"):
            return self._repair_misbound_prior_download(
                capture_job_id, old_task_id=old_task_id, candidate_id=candidate_id,
            )

    def _repair_misbound_prior_download(
        self, capture_job_id: str, *, old_task_id: str, candidate_id: str,
    ) -> dict[str, Any]:
        """Claim one correction when an older room task was adopted without a create call.

        Call under the existing Xiaocao source slot. An interrupted dispatch is
        never repeated here; reconcile the exact candidate with the provider first.
        """
        from .human_playback import _claim_json
        from .xiaocao_wechat import _observed_native_finite_playlist

        current = self.capture_store.latest(capture_job_id)
        if not current or current.get("status") != "downloaded":
            raise EnrichmentError("misbound repair requires the exact downloaded ledger state")
        candidate = current.get("candidate") or {}
        if (not candidate_id or candidate.get("id") != candidate_id
            or current.get("download_task_id") != old_task_id or not old_task_id
            or not current.get("source_subscription_id") or not current.get("source_published_at")
            or not (current.get("native_media_lineage") or {}).get("media_resource_sha256")
            or any(current.get(key) for key in ("netdisk_job_id", "handoff_id", "media_sha256"))):
            raise EnrichmentError("misbound repair capture identity or downstream state is invalid")
        if any(self._event(name, capture_job_id=capture_job_id) for name in
               ("media_validated", "cloud_handoff_published", "netdisk_prepared")):
            raise EnrichmentError("misbound repair has downstream evidence")
        history = [row for row in self.capture_store.events() if row.get("job_id") == capture_job_id]
        stages = [row for row in history if row.get("event") in {"download_claimed", "download_started", "download_completed"}]
        if (len(stages) != 3 or [row.get("event") for row in stages] !=
            ["download_claimed", "download_started", "download_completed"]
            or stages[0].get("download_task_id") or stages[1].get("download_task_id") != old_task_id
            or stages[2].get("download_task_id") != old_task_id):
            raise EnrichmentError("download claim history is uncertain")
        tasks = self.sniffer.complete_tasks_for_reconciliation()
        old = [t for t in tasks if str(t.get("id") or "") == old_task_id]
        if len(old) != 1:
            raise EnrichmentError("misbound prior task is unavailable or ambiguous")
        labels = ((old[0].get("meta") or {}).get("labels") or
                  ((old[0].get("meta") or {}).get("req") or {}).get("labels") or {})
        try:
            earlier = datetime.fromisoformat(str(old[0]["createdAt"])) < datetime.fromisoformat(str(current["created_at"]))
        except (KeyError, TypeError, ValueError):
            earlier = False
        if (not earlier or str(labels.get("capture_id") or "") in ("", candidate_id)
            or labels.get("live_id") != candidate.get("live_id")
            or str(old[0].get("status") or "").lower() != "done"):
            raise EnrichmentError("prior task is not proven to be a different earlier candidate")
        if any(str((((t.get("meta") or {}).get("labels") or
                      ((t.get("meta") or {}).get("req") or {}).get("labels") or {}).get("capture_id")) or "") == candidate_id
               for t in tasks):
            raise EnrichmentError("candidate task already exists; reconcile it before repair")
        try:
            claimed_at = datetime.fromisoformat(str(stages[0]["updated_at"]))
            for task in tasks:
                created_at = datetime.fromisoformat(str(task["createdAt"]))
                task_labels = ((task.get("meta") or {}).get("labels") or
                               ((task.get("meta") or {}).get("req") or {}).get("labels") or {})
                if created_at >= claimed_at and not task_labels.get("capture_id"):
                    raise EnrichmentError("unlabelled recent provider task requires reconciliation")
        except (KeyError, ValueError, TypeError) as exc:
            raise EnrichmentError("provider task chronology is incomplete") from exc
        fresh = resolve_candidate(current, self.sniffer.candidates())
        url = urlsplit(str((fresh or {}).get("url") or ""))
        resource_hash = hashlib.sha256(urlunsplit((url.scheme, url.netloc, url.path, "", "")).encode()).hexdigest()
        if (not fresh or fresh.get("id") != candidate_id or fresh.get("media_type") != "m3u8"
            or url.scheme != "https" or resource_hash != (current.get("native_media_lineage") or {}).get("media_resource_sha256")):
            raise EnrichmentError("exact retained media candidate is unavailable")
        try:
            captured_at = datetime.fromisoformat(str(fresh["captured"]))
            if captured_at.tzinfo is None:
                captured_at = captured_at.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            finite = _observed_native_finite_playlist(fresh, self.sniffer_binary.parent / "elive_live_debug",
                datetime.fromisoformat(str(current["created_at"])), captured_at)
        except (KeyError, OSError, ValueError) as exc:
            raise EnrichmentError("finite replay evidence is unavailable") from exc
        if finite.get("candidate_id") != candidate_id or finite.get("media_resource_sha256") != resource_hash:
            raise EnrichmentError("finite replay evidence changed its resource binding")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        claim = self.output_dir / f"misbound-download-repair-{capture_job_id}.json"
        try:
            _claim_json(claim, {"capture_job_id": capture_job_id, "old_task_id": old_task_id,
                                "candidate_id": candidate_id, "state": "dispatch_claimed"})
        except FileExistsError as exc:
            raise EnrichmentError("repair dispatch already claimed; reconcile without resubmission") from exc
        claimed = self.capture_store.transition(current, "misbound_download_repair_claimed",
            status="misbound_repair_dispatch_claimed", misbound_old_task_id=old_task_id,
            download_task_id=None, download_task=None, media_path=None,
            misbound_repair_finite_playlist=finite)
        task_id = self.sniffer.start_download(fresh)
        return self.capture_store.transition(claimed, "misbound_download_repair_started",
            status="downloading", download_task_id=task_id)

    @staticmethod
    def _candidate_from_source_task(
        task: dict[str, Any],
        *,
        source_job_id: str,
        candidate_id: str,
        live_id: str,
    ) -> dict[str, Any] | None:
        """Recover exact candidate identity after the sniffer retires its row."""
        meta = task.get("meta") or {}
        req = meta.get("req") or {}
        labels = meta.get("labels") or req.get("labels") or {}
        opts = meta.get("opts") or {}
        if (
            str(labels.get("capture_id") or "") != candidate_id
            or str(labels.get("live_id") or "") != live_id
            or (
                labels.get("source_job_id")
                and str(labels["source_job_id"]) != source_job_id
            )
        ):
            return None
        candidate = {
            "id": candidate_id,
            "live_id": live_id,
            "filename": str(opts.get("name") or ""),
            "media_type": str(labels.get("media_type") or ""),
        }
        return {key: value for key, value in candidate.items() if value}

    def advance_capture(
        self,
        capture_job_id: str,
        *,
        recorded_media_url: str | None = None,
    ) -> dict[str, Any]:
        current = self.capture_store.latest(capture_job_id)
        if current is None:
            raise EnrichmentError("capture job does not exist")
        if current.get("user_resume_required") is True:
            return current
        if current.get('recorded_parts') and not current.get('candidate'):
            return current
        if current.get('recorded_parts'):
            from .recorded_parts import advance_recorded_parts
            item = _read_json(self.output_dir.parent.parent/'manifest.json')['items'][
                current['source_subscription_id']]
            return advance_recorded_parts(self,item)
        if current.get("status") == "awaiting_capture":
            source_job_id = str(current.get("source_job_id") or "")
            if source_job_id:
                source_job = self.sniffer.xiaoetong_source_job(source_job_id)
                expected_source = current.get("expected_source") or {}
                expected_live = str(
                    expected_source.get("source_resource_id") or ""
                )
                if (
                    source_job.get("live_id")
                    and source_job.get("live_id") != expected_live
                ):
                    raise EnrichmentError(
                        "Xiaoetong source job changed its live binding"
                    )
                source_status = str(source_job.get("status") or "")
                if source_status in {"failed", "error", "cancelled"}:
                    raise EnrichmentError(
                        "Xiaoetong source job failed before task creation"
                    )
                if source_status != "task_created":
                    return {
                        "event": "capture_pending",
                        "status": "awaiting_capture",
                        "capture_job_id": capture_job_id,
                        "source_job_id": source_job_id,
                        "source_job_status": source_status,
                    }
                source_task_id = str(source_job.get("task_id") or "")
                source_task = next(
                    (
                        task
                        for task in self.sniffer.tasks()
                        if str(task.get("id") or "") == source_task_id
                    ),
                    None,
                )
                if (
                    source_task is None
                    or str(source_task.get("status") or "").lower()
                    in FAILED_DOWNLOAD_STATUSES
                ):
                    source_job = self.sniffer.retry_xiaoetong_source_job(
                        source_job_id
                    )
                    if source_job.get("live_id") != expected_live:
                        raise EnrichmentError(
                            "retried Xiaoetong source job changed its live binding"
                        )
                    source_status = str(source_job.get("status") or "")
                    if source_status != "task_created":
                        return {
                            "event": "capture_pending",
                            "status": "awaiting_capture",
                            "capture_job_id": capture_job_id,
                            "source_job_id": source_job_id,
                            "source_job_status": source_status,
                        }
                current = self.capture_store.transition(
                    current,
                    "source_task_bound",
                    status="awaiting_capture",
                    source_job_status=source_status,
                    source_candidate_id=str(
                        source_job.get("candidate_id") or ""
                    ),
                    source_task_id=str(source_job.get("task_id") or ""),
                )
                source_task_id = str(source_job.get("task_id") or "")
                if (
                    source_task is None
                    or str(source_task.get("id") or "") != source_task_id
                ):
                    source_task = next(
                        (
                            task
                            for task in self.sniffer.tasks()
                            if str(task.get("id") or "") == source_task_id
                        ),
                        None,
                    )
                task_candidate = (
                    self._candidate_from_source_task(
                        source_task,
                        source_job_id=source_job_id,
                        candidate_id=str(source_job.get("candidate_id") or ""),
                        live_id=expected_live,
                    )
                    if source_task is not None
                    else None
                )
                candidates: list[dict[str, Any]] = []
                if task_candidate is not None:
                    detected = self.capture_store.bind_source_candidate(
                        current,
                        [task_candidate],
                        candidate_id=str(source_job.get("candidate_id") or ""),
                    )
                else:
                    candidates = self.sniffer.candidates()
                    detected = self.capture_store.bind_source_candidate(
                        current,
                        candidates,
                        candidate_id=str(source_job.get("candidate_id") or ""),
                    )
                if detected is None:
                    if (
                        source_task is not None
                        and str(source_task.get("status") or "").lower()
                        in FAILED_DOWNLOAD_STATUSES
                    ):
                        detected = self.capture_store.bind_source_candidate(
                            current,
                            candidates,
                            candidate_id=str(source_job.get("candidate_id") or ""),
                            allow_latest=True,
                        )
            else:
                candidates = self.sniffer.candidates()
                detected = self.capture_store.detect_capture(current, candidates)
            if detected is None:
                return {
                    "event": "capture_pending",
                    "status": "awaiting_capture",
                    "capture_job_id": capture_job_id,
                }
            current = detected
        if current.get("status") == "captured":
            current = self.capture_store.transition(
                current,
                "download_claimed",
                status="download_claimed",
                download_idempotency_key=_sha256_text(
                    f"download:{current['candidate_key']}"
                ),
            )
        if current.get("status") == "download_claimed":
            catalogue = current.get("source_catalogue")
            tasks = (self.sniffer.complete_tasks_for_reconciliation()
                     if catalogue else self.sniffer.tasks())
            matches = self._matching_tasks(current, tasks)
            if catalogue:
                exact = []
                for task in tasks:
                    meta = task.get("meta") or {}
                    labels = meta.get("labels") or (meta.get("req") or {}).get("labels") or {}
                    same_resource = labels.get("recorded_resource_id") == catalogue["resource_id"]
                    same_file = labels.get("recorded_media_file_id") == current["expected_media_file_id"]
                    same_capture = labels.get("capture_id") == current["candidate"]["id"]
                    if not (same_resource or same_file or same_capture):
                        continue
                    if not (same_resource and same_file and same_capture and task in matches):
                        raise EnrichmentError("catalogue download claim conflicts with an existing task")
                    exact.append(task)
                matches = exact
            source_task_id = str(current.get("source_task_id") or "")
            if source_task_id:
                source_matches = [
                    task
                    for task in matches
                    if str(task.get("id") or "") == source_task_id
                ]
                if not source_matches:
                    return current
                task_id = source_task_id
            elif len(matches) > 1:
                raise EnrichmentError("multiple download tasks match one live_id")
            elif matches:
                task_id = str(matches[0]["id"])
            else:
                candidate = resolve_candidate(current, self.sniffer.candidates())
                if candidate is None:
                    raise EnrichmentError("captured live is unavailable for download")
                if recorded_media_url:
                    candidate = bind_recorded_media_url(
                        candidate,
                        recorded_media_url,
                        media_file_id=str(
                            current.get("expected_media_file_id") or ""
                        ),
                    )
                task_id = self.sniffer.start_download(candidate)
            current = self.capture_store.transition(
                current,
                "download_started",
                status="downloading",
                download_task_id=task_id,
            )
        if current.get("status") == "downloading":
            tasks = self.sniffer.tasks()
            # A pause may be persisted while this provider read is in flight.
            # Never overwrite that control decision with a stale progress row.
            fresh = self.capture_store.latest(capture_job_id)
            if fresh and fresh.get("user_resume_required") is True:
                return fresh
            current = (
                self.capture_store.reconcile_download(current, tasks)
                or current
            )
            if current.get("source_job_id") and current.get("status") == "downloading":
                task_id = str(current.get("download_task_id") or "")
                task = next(
                    (row for row in tasks if str(row.get("id") or "") == task_id),
                    None,
                )
                progress = task.get("progress") if isinstance(task, dict) else None
                downloaded = (
                    int(progress.get("downloaded") or 0)
                    if isinstance(progress, dict)
                    else 0
                )
                if (
                    task is not None
                    and str(task.get("status") or "").lower() == "pause"
                    and downloaded <= 0
                ):
                    return self.capture_store.transition(
                        current,
                        "source_retry_pending",
                        status="awaiting_capture",
                    )
        if current.get("status") == "download_failed":
            fresh = self.capture_store.latest(capture_job_id)
            if fresh and fresh.get("user_resume_required") is True:
                return fresh
            labels = ((current.get("download_task") or {}).get("meta") or {}).get("labels") or {}
            if current.get("media_repair") or labels.get("checkpoint_basis") == "verified_hls_segments" or labels.get("hls_finite") == "true":
                raise EnrichmentDiagnosticError(
                    "checkpoint download interrupted; preserve and resume the original task",
                    category="transport_error", code="checkpoint_download_interrupted",
                    stage="compressed_capture",
                )
            if current.get("source_job_id"):
                return self.capture_store.transition(
                    current,
                    "source_retry_pending",
                    status="awaiting_capture",
                )
            candidate = resolve_candidate(current, self.sniffer.candidates())
            if candidate is None:
                raise EnrichmentError("failed live is unavailable for exact retry")
            if recorded_media_url:
                candidate = bind_recorded_media_url(
                    candidate,
                    recorded_media_url,
                    media_file_id=str(
                        current.get("expected_media_file_id") or ""
                    ),
                )
            claimed = self.capture_store.transition(
                current,
                "download_retry_claimed",
                status="download_retry_claimed",
                retry_idempotency_key=_sha256_text(
                    f"retry:{current['candidate_key']}"
                ),
            )
            task_id = self.sniffer.start_download(candidate, force=True)
            current = self.capture_store.transition(
                claimed,
                "download_restarted",
                status="downloading",
                download_task_id=task_id,
            )
        return current

    def pause_capture(self, capture_job_id: str) -> dict[str, Any]:
        """Persist the user's execution gate before cancelling the exact task."""
        current = self.capture_store.latest(capture_job_id)
        if current is None or current.get("status") != "downloading":
            raise EnrichmentError("only an existing download can be paused")
        task_id = str(current.get("download_task_id") or "")
        if not task_id:
            raise EnrichmentError("pause requires the original task")
        if current.get("paused_task_receipt") and current.get("user_resume_required") is True:
            return {**current, "idempotent_replay": True}
        claimed = self.capture_store.transition(current, "capture_user_pause_claimed",
            user_resume_required=True, user_paused_at=self._clock().isoformat(timespec="seconds"))
        self.sniffer.pause_task(task_id)
        task = next((t for t in self.sniffer.tasks() if t.get("id") == task_id), None)
        if task is None or task.get("status") != "pause":
            raise EnrichmentError("pause requires exact task readback; execution remains gated")
        return self.capture_store.transition(claimed, "capture_user_paused",
            paused_task_receipt={"id": task_id, "status": "pause",
                "downloaded_bytes": int((task.get("progress") or {}).get("downloaded") or 0)})

    def resume_interrupted_capture(self, capture_job_id: str, *, stalled_media_repair: bool = False,
        user_resume_authorized: bool = False) -> dict[str, Any]:
        """One diagnosed continuation of the same durable paused stream task."""
        current = self.capture_store.latest(capture_job_id)
        if current is None or current.get("status") != "downloading":
            raise EnrichmentError("interrupted capture is not downloading")
        if current.get("user_resume_required") is True and not user_resume_authorized:
            raise EnrichmentError("user-paused capture requires explicit resume authorization")
        if current.get('recorded_parts'):
            if stalled_media_repair:
                raise EnrichmentError('recorded part stall requires paused-task reconciliation')
            from .recorded_parts import resume_recorded_part
            return resume_recorded_part(self,current,
                                       user_resume_authorized=user_resume_authorized)
        task_id = str(current.get("download_task_id") or "")
        matches = [t for t in self.sniffer.tasks() if str(t.get("id") or "") == task_id]
        if not task_id or len(matches) != 1:
            raise EnrichmentError("exact interrupted task is unavailable")
        task = matches[0]
        claim_key = "stalled_resume_claim" if stalled_media_repair else "interrupted_resume_claim"
        if current.get(claim_key):
            return {**current, "idempotent_replay": True}
        meta = task.get("meta") or {}
        labels = (meta.get("req") or {}).get("labels") or meta.get("labels") or {}
        candidate = current.get("candidate") or {}
        if (
            task.get("status") != ("running" if stalled_media_repair else "pause") or task.get("protocol") != "stream"
            or not candidate.get("id") or (not candidate.get("live_id") and not self._recorded_task_binding(current,labels))
            or labels.get("capture_id") != candidate["id"]
            or labels.get("live_id") != candidate["live_id"]
            or labels.get("type") != "live_capture"
            or str(labels.get("compress")).lower() != "true"
            or str(labels.get("compress_inline")).lower() != "true"
        ):
            raise EnrichmentError("paused task does not bind the original compressed capture")
        if current.get("user_resume_required") is True:
            current = self.capture_store.transition(current, "capture_user_resume_authorized",
                user_resume_required=False, user_resumed_at=self._clock().isoformat(timespec="seconds"))
        proof = {"task_id": task_id, "candidate_id": candidate["id"]}
        if stalled_media_repair:
            opts = meta.get("opts") or {}
            name = str(task.get("name") or opts.get("name") or "")
            directory = str(opts.get("path") or "")
            if not directory or Path(name).name != name or not name.endswith("-compressed.mp4"):
                raise EnrichmentError("stalled task lacks an exact compressed target")
            media = Path(directory).expanduser() / name
            stamp = media.stat()
            age = datetime.now().timestamp() - stamp.st_mtime
            if stamp.st_size <= 0 or age < 300:
                raise EnrichmentError("compressed output is not proven stalled")
            proof.update({"media_size_bytes": stamp.st_size, "media_mtime": stamp.st_mtime,
                          "stale_seconds": round(age, 1)})
        claimed = self.capture_store.transition(current, "interrupted_task_resume_claimed",
            **{claim_key: proof})
        if stalled_media_repair:
            self.sniffer.pause_task(task_id)
            paused = [t for t in self.sniffer.tasks() if str(t.get("id") or "") == task_id]
            if len(paused) != 1 or paused[0].get("status") != "pause":
                raise EnrichmentError("same-task pause is not verified")
        response = self.sniffer.resume_task(task_id)
        if response.get("id") != task_id:
            raise EnrichmentError("task resume changed the original identity")
        return self.capture_store.transition(claimed, "interrupted_task_resumed",
            **{"stalled_resume_receipt" if stalled_media_repair else "interrupted_resume_receipt": response})

    def reconcile_completed_capture(self, capture_job_id: str) -> dict[str, Any]:
        """Recover a complete compressed artifact after a sniffer interruption."""
        current = self.capture_store.latest(capture_job_id)
        if current is None:
            raise EnrichmentError("capture job does not exist")
        if current.get("status") == "downloaded":
            self.validate_media(capture_job_id)
            return {**current, "idempotent_replay": True}
        if current.get("status") != "downloading":
            raise EnrichmentError("capture is not awaiting download reconciliation")

        task_id = str(current.get("download_task_id") or "")
        matches = [
            task
            for task in self.sniffer.tasks()
            if str(task.get("id") or "") == task_id
        ]
        if len(matches) != 1:
            raise EnrichmentError("exact interrupted download task is unavailable")
        task = matches[0]
        if str(task.get("status") or "").lower() != "pause":
            raise EnrichmentError("interrupted download task is not durably paused")
        if str(task.get("protocol") or "").lower() != "stream":
            raise EnrichmentError("interrupted download task is not a stream capture")

        candidate = current.get("candidate") or {}
        meta = task.get("meta") or {}
        req = meta.get("req") or {}
        labels = req.get("labels") or meta.get("labels") or {}
        opts = meta.get("opts") or {}
        live_id = str(candidate.get("live_id") or "")
        capture_id = str(candidate.get("id") or "")
        if (
            (not live_id and not self._recorded_task_binding(current,labels))
            or not capture_id
            or str(labels.get("live_id") or "") != live_id
            or str(labels.get("capture_id") or "") != capture_id
            or str(labels.get("type") or "") != "live_capture"
            or str(labels.get("compress") or "").lower() != "true"
            or str(labels.get("compress_inline") or "").lower() != "true"
        ):
            raise EnrichmentError("paused task does not prove the compressed capture path")

        source_name = str(candidate.get("filename") or "")
        expected_name = (
            source_name.removesuffix(".mp4") + "-compressed.mp4"
            if source_name.endswith(".mp4")
            else ""
        )
        task_name = str(task.get("name") or opts.get("name") or "")
        directory = str(opts.get("path") or "")
        if not expected_name or task_name != expected_name or not directory:
            raise EnrichmentError("paused task media target does not match the capture")
        media = (Path(directory).expanduser() / task_name).resolve()
        if not media.is_file() or media.stat().st_size <= 0:
            raise EnrichmentError("paused task compressed artifact is missing")
        raw_name = media.name.removesuffix("-compressed.mp4") + ".mp4"
        if (media.parent / raw_name).exists():
            raise EnrichmentError("interrupted capture retained a raw source video")

        try:
            expected_duration = float(labels.get("hls_duration_sec") or 0)
        except (TypeError, ValueError) as exc:
            raise EnrichmentError("paused task has invalid HLS duration evidence") from exc
        if expected_duration < 60:
            raise EnrichmentError("paused task is missing HLS duration evidence")
        result = self._runner(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration,size",
                "-of",
                "json",
                str(media),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        try:
            probe = json.loads(result.stdout)["format"]
            duration = float(probe["duration"])
            size = int(probe["size"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise EnrichmentError("paused compressed capture could not be probed") from exc
        if not finite_duration_matches(duration, expected_duration):
            raise EnrichmentError("paused compressed capture duration does not match HLS")

        return self.capture_store.transition(
            current,
            "download_completed_reconciled",
            status="downloaded",
            download_task=task,
            media_path=str(media),
            provider_status_observed="pause",
            media_size_bytes=size,
            media_duration_seconds=duration,
            expected_duration_seconds=expected_duration,
            reconciliation_reason="sniffer_interrupted_after_complete_media",
        )

    @staticmethod
    def _recorded_task_binding(capture: dict[str, Any], labels: dict[str, Any]) -> bool:
        binding=capture.get('recorded_replay_binding') or {}
        source=capture.get('expected_source') or {}
        path=Path(str(binding.get('proof_path') or ''))
        try:
            return bool(binding and path.is_file()
                and hashlib.sha256(path.read_bytes()).hexdigest()==binding.get('proof_sha256')
                and source==canonical_xiaoetong_source(f"https://{binding['app_id']}.h5.xiaoeknow.com/p/course/video/{binding['recording']['resource_id']}")
                and labels.get('recorded_resource_id')==binding['recording']['resource_id']
                and labels.get('recorded_media_file_id')==capture.get('expected_media_file_id')==binding['media_file_id']
                and labels.get('capture_id')==(capture.get('candidate') or {}).get('id')==binding['candidate_id'])
        except (OSError,KeyError,TypeError,ValueError):
            return False

    @staticmethod
    def _capture_contract(capture: dict[str, Any]) -> dict[str, Any]:
        candidate = capture.get("candidate")
        task = capture.get("download_task")
        labels = ((task or {}).get("meta") or {}).get("labels") or {}
        live_id = str((candidate or {}).get("live_id") or "")
        expected_source = capture.get("expected_source") or {}
        resource_id = str(expected_source.get("source_resource_id") or "")
        recorded = resource_id.startswith("v_")
        candidate_key = str(capture.get("candidate_key") or "")
        candidate_id = str((candidate or {}).get("id") or "")
        baseline = set(capture.get("baseline_candidate_keys") or [])
        if capture.get('recorded_parts'):
            from .recorded_parts import verify_assembly
            item=dict(identity=capture.get('source_subscription_id'),
                      capture_job_id=capture['job_id'],
                      published_at=capture.get('source_published_at'),
                      message_sha256=capture.get('source_message_sha256'))
            verify_assembly(capture,item)
            if (capture.get('status')!='downloaded'
                or not XiaocaoLiveService._recorded_task_binding(capture,labels)):
                raise EnrichmentError('recorded parts capture contract changed')
            return {'live_id':live_id,'capture_id':candidate_id,
                    'captured_at':str((candidate or {}).get('captured') or ''),
                    'title':str((candidate or {}).get('title') or '')}
        native_fresh = False
        lineage = capture.get("native_media_lineage") or {}
        anchors = lineage.get("metadata_anchors") or []
        app_id = str(expected_source.get("source_app_id") or "")
        if (
            lineage.get("method") == "native_v2_merchant_response"
            and candidate_id and f"id:{candidate_id}" not in baseline
            and resource_id == live_id
            and expected_source.get("source_identity") == f"xiaoetong:{app_id}:{live_id}"
            and str(labels.get("capture_id") or "") == candidate_id
            and _SHA256.fullmatch(str(lineage.get("media_resource_sha256") or ""))
            and len(anchors) == 1
            and isinstance(anchors[0], dict)
        ):
            anchor = anchors[0]
            try:
                captured_at = datetime.fromisoformat(str((candidate or {}).get("captured") or ""))
                if captured_at.tzinfo is None:
                    captured_at = captured_at.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                armed_at = datetime.fromisoformat(str(
                    capture.get("native_repair_armed_at") or capture.get("created_at") or ""))
                native_fresh = bool(
                    armed_at.tzinfo is not None and captured_at > armed_at
                    and anchor.get("candidate_id") == candidate_id
                    and anchor.get("app_id") == app_id
                    and anchor.get("live_id") == live_id
                    and anchor.get("source_host") == "xet.kj1team.cn"
                    and anchor.get("source_path") == "/_alive/v2/get_lookback_url"
                    and _SHA256.fullmatch(str(anchor.get("response_sha256") or ""))
                    and _SHA256.fullmatch(str(anchor.get("base_info_sha256") or ""))
                )
            except (TypeError, ValueError):
                native_fresh = False
        identity_proven = (
            recorded
            and candidate_id
            and candidate_key == f"id:{candidate_id}"
            and candidate_key not in baseline
            and _MEDIA_FILE_ID.fullmatch(
                str(capture.get("expected_media_file_id") or "")
            )
            is not None
        ) or (
            not recorded
            and live_id
            and candidate_key == f"live:{live_id}"
            and (candidate_key not in baseline or native_fresh)
            and str(labels.get("live_id") or "") == live_id
        )
        if (
            capture.get("status") != "downloaded"
            or not identity_proven
            or str(labels.get("type") or "") != "live_capture"
            or str(labels.get("compress") or "").lower() != "true"
            or str(labels.get("compress_inline") or "").lower() != "true"
        ):
            raise EnrichmentError("capture ledger does not prove the Ticket 03 path")
        return {
            "live_id": live_id,
            "capture_id": candidate_id,
            "captured_at": str((candidate or {}).get("captured") or ""),
            "title": str((candidate or {}).get("title") or ""),
        }

    def validate_media(self, capture_job_id: str) -> dict[str, Any]:
        capture = self.capture_store.latest(capture_job_id)
        if capture is None:
            raise EnrichmentError("capture job does not exist")
        identity = self._capture_contract(capture)
        media = Path(str(capture.get("media_path") or "")).expanduser().resolve()
        compressed_name = compressed_media_name(media.name)
        if (
            not media.is_file()
            or compressed_name is None
            or media.stat().st_size <= 0
        ):
            raise EnrichmentError("compressed capture artifact is missing or invalid")
        assert compressed_name is not None
        raw_names = {
            compressed_name[1] + ".mp4",
            compressed_name[1] + (compressed_name[2] or "") + ".mp4",
        }
        if any((media.parent / name).exists() for name in raw_names):
            raise EnrichmentError("normal capture path retained a raw source video")
        result = self._runner(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration,size",
                "-of",
                "json",
                str(media),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        try:
            probe = json.loads(result.stdout)["format"]
            duration = float(probe["duration"])
            size = int(probe["size"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise EnrichmentError("compressed capture could not be probed") from exc
        labels = ((capture.get("download_task") or {}).get("meta") or {}).get(
            "labels"
        ) or {}
        expected_duration = labels.get("hls_duration_sec")
        if capture.get('recorded_parts'):
            expected_duration = capture['recorded_parts']['assembly']['expected_duration_seconds']
        if not expected_duration and (capture.get("candidate") or {}).get("media_type") == "mp4":
            expected_duration = duration
        if not finite_duration_matches(duration, expected_duration):
            media_sha = _sha256_file(media)
            rejected = self._event("media_integrity_rejected", capture_job_id=capture_job_id)
            if rejected is None or rejected.get("media_sha256") != media_sha:
                self._append(
                    "media_integrity_rejected", status="repair_required",
                    capture_job_id=capture_job_id,
                    download_task_id=capture.get("download_task_id"),
                    media_sha256=media_sha,
                    media_size_bytes=media.stat().st_size,
                    failure_code="compressed_media_duration_mismatch",
                    accepted=False,
                )
            raise EnrichmentDiagnosticError(
                "compressed capture duration is implausible",
                category="contract_error", code="compressed_media_duration_mismatch",
                stage="compressed_capture",
            )
        media_sha = _sha256_file(media)
        existing = self._event("media_validated")
        if (
            existing
            and existing.get("capture_job_id") == capture_job_id
            and existing.get("media_sha256") == media_sha
        ):
            return {**existing, "idempotent_replay": True}
        return self._append(
            "media_validated",
            status="media_validated",
            capture_job_id=capture_job_id,
            live_id=identity["live_id"],
            capture_id=identity["capture_id"],
            captured_at=identity["captured_at"],
            media_path=str(media),
            media_basename=media.name,
            media_sha256=media_sha,
            media_size_bytes=size,
            media_duration_seconds=duration,
            raw_source_retained=False,
            idempotent_replay=False,
        )

    def cleanup_snapshot(self) -> dict[str, Any]:
        pids = self._sniffer_pids()
        listeners: dict[str, bool] = {}
        for port in (2022, 2023):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
                client.settimeout(0.2)
                listeners[str(port)] = client.connect_ex(("127.0.0.1", port)) == 0
        try:
            self.sniffer.status()
            api_unavailable = False
        except SnifferError:
            api_unavailable = True
        result = self._runner(
            ["scutil", "--proxy"],
            check=True,
            capture_output=True,
            text=True,
        )
        flags = {}
        for name in (
            "HTTPEnable",
            "HTTPSEnable",
            "ProxyAutoConfigEnable",
            "SOCKSEnable",
        ):
            match = re.search(rf"\b{name}\s*:\s*(\d+)", result.stdout)
            flags[name] = int(match.group(1)) if match else -1
        owned_active = False
        for prefix in ("HTTP", "HTTPS"):
            host = re.search(rf"\b{prefix}Proxy\s*:\s*(\S+)", result.stdout)
            port = re.search(rf"\b{prefix}Port\s*:\s*(\d+)", result.stdout)
            if flags[prefix + "Enable"] == 1 and host and port:
                owned_active |= host.group(1) in {"127.0.0.1", "localhost"} and port.group(1) == "2023"
        services = self._runner(
            ["networksetup", "-listallnetworkservices"],
            check=True, capture_output=True, text=True, timeout=3,
        ).stdout.splitlines()[1:]
        for service in services:
            name = service.strip().removeprefix("*").strip()
            if not name:
                continue
            lines = self._runner(
                ["networksetup", "-getautoproxyurl", name],
                check=True, capture_output=True, text=True, timeout=3,
            ).stdout.splitlines()
            owned_active |= (
                "URL: http://127.0.0.1:2023/proxy.pac" in lines
                and "Enabled: Yes" in lines
            )
        return {
            "process_gone": not pids,
            "listeners": listeners,
            "api_status_unavailable": api_unavailable,
            "proxy_flags": flags,
            "capture_proxy_detached": not owned_active,
            "observed_at": self._clock().isoformat(timespec="seconds"),
        }

    def _disable_owned_capture_pac(self) -> None:
        """Detach only this adapter's PAC before stopping its local server."""
        own_url = "http://127.0.0.1:2023/proxy.pac"
        # scutil projects the current network only. A service left behind by a
        # network switch can still have our PAC enabled and break on reconnect.
        services = self._runner(
            ["networksetup", "-listallnetworkservices"],
            check=True, capture_output=True, text=True, timeout=3,
        ).stdout.splitlines()[1:]
        for service in services:
            name = service.strip().removeprefix("*").strip()
            if not name:
                continue
            info = self._runner(
                ["networksetup", "-getautoproxyurl", name],
                check=True, capture_output=True, text=True, timeout=3,
            ).stdout
            if (
                f"URL: {own_url}" not in info.splitlines()
                or "Enabled: Yes" not in info.splitlines()
            ):
                continue
            self._runner(
                ["networksetup", "-setautoproxystate", name, "off"],
                check=True, capture_output=True, text=True, timeout=3,
            )
            verified = self._runner(
                ["networksetup", "-getautoproxyurl", name],
                check=True, capture_output=True, text=True, timeout=3,
            ).stdout.splitlines()
            if "Enabled: No" not in verified:
                raise EnrichmentError(f"capture PAC detachment was not verified: {name}")

    def restart_sniffer_for_download_repair(
        self, capture_job_id: str, *, replacement_binary: Path,
    ) -> dict[str, Any]:
        """Restart the sole backend without recording terminal media cleanup."""
        current = self.capture_store.latest(capture_job_id)
        if current is None or current.get("status") != "download_retry_claimed":
            raise EnrichmentError("download repair must be durably held")
        tasks = self.sniffer.tasks()
        if any(row.get("status") in {"running", "ready", "wait"} for row in tasks):
            raise EnrichmentError("active downloads block backend repair")
        task = next((row for row in tasks if row.get("id") == current.get("download_task_id")), None)
        if task is None or task.get("status") != "error" or int((task.get("progress") or {}).get("downloaded") or 0) != 0:
            raise EnrichmentError("backend repair requires a proven zero-byte failure")
        return self._replace_sniffer_for_repair(current, replacement_binary=replacement_binary)

    def install_sniffer_repair_after_cleanup(self, capture_job_id: str, *, replacement_binary: Path) -> dict[str, Any]:
        """Deploy a tested local backend only after exact completed-media cleanup."""
        cleanup = self._event("capture_cleanup_completed", capture_job_id=capture_job_id)
        capture = self.capture_store.latest(capture_job_id)
        if cleanup is None or capture is None or capture.get("status") != "downloaded":
            raise EnrichmentError("backend installation requires exact completed capture cleanup")
        proof_path = Path(cleanup["cleanup_evidence_path"])
        if _sha256_file(proof_path) != cleanup["cleanup_evidence_sha256"]:
            raise EnrichmentError("completed cleanup evidence changed")
        proof = json.loads(proof_path.read_text())
        if proof.get("capture_job_id") != capture_job_id:
            raise EnrichmentError("completed cleanup belongs to another capture")
        validate_cleanup_evidence(proof)
        replacement, installed = replacement_binary.resolve(), self.sniffer_binary.resolve()
        if replacement.parent != installed.parent or replacement == installed or not replacement.is_file():
            raise EnrichmentError("backend replacement path is invalid")
        if self._sniffer_pids():
            raise EnrichmentError("running singleton blocks post-cleanup installation")
        validate_cleanup_evidence(self.cleanup_snapshot())
        previous_sha = _sha256_file(installed)
        backup = installed.with_name(installed.name + ".pre-network-repair-" + previous_sha[:12])
        if not backup.exists():
            shutil.copy2(installed, backup)
        os.replace(replacement, installed)
        return self._append("backend_installed_after_cleanup", capture_job_id=capture_job_id,
            previous_binary_sha256=previous_sha, repaired_binary_sha256=_sha256_file(installed),
            backup_binary=str(backup), sniffer_started=False)

    def restart_sniffer_for_native_observation_repair(
        self, capture_job_id: str, *, replacement_binary: Path,
        candidate_id: str, source_identity: str, playback_window_closed: bool,
    ) -> dict[str, Any]:
        """Retain an unaccepted native observation across one backend repair.

        This is not source/media acceptance. The renewed candidate must still
        prove merchant lineage and the exact same media before any download.
        """
        current = self.capture_store.latest(capture_job_id)
        if current is None or current.get("status") != "awaiting_capture" or any(
            current.get(key) for key in ("expected_source", "candidate", "source_job_id", "download_task_id")
        ):
            raise EnrichmentError("native observation repair requires an unbound capture")
        if playback_window_closed is not True:
            raise EnrichmentError("native observation repair requires verified course closure")
        match = re.fullmatch(r"xiaoetong:(app[A-Za-z0-9]+):(l_[A-Za-z0-9]+)", source_identity)
        if match is None:
            raise EnrichmentError("native observation identity is invalid")
        if any(row.get("status") in {"running", "ready", "wait"} for row in self.sniffer.tasks()):
            raise EnrichmentError("active downloads block backend repair")
        candidates = [row for row in self.sniffer.candidates()
            if row.get("id") == candidate_id and row.get("live_id") == match.group(2)]
        if len(candidates) != 1:
            raise EnrichmentError("native observation is missing or ambiguous")
        candidate = candidates[0]
        url = urlsplit(str(candidate.get("url") or ""))
        origin = urlsplit(str(candidate.get("source_url") or ""))
        resource = urlunsplit((url.scheme, url.netloc, url.path, "", ""))
        source_resource = urlunsplit((origin.scheme, origin.netloc, origin.path, "", ""))
        direct_eof = (resource == source_resource and candidate.get("source_path") == url.path
            and not candidate.get("json_path") and Path(url.path).name == "playlist_eof.m3u8")
        if not direct_eof:
            from .xiaocao_wechat import _native_v2_merchant_lineage
            captured_at = datetime.fromisoformat(candidate["captured"]).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            _native_v2_merchant_lineage(candidate, app_id=match.group(1), live_id=match.group(2),
                armed_at=datetime.fromisoformat(current["created_at"]), captured_at=captured_at,
                debug_root=self.sniffer_binary.parent / "elive_live_debug")
        if (url.scheme != "https" or not url.hostname or url.username or url.password
            or candidate.get("media_type") != "m3u8"):
            raise EnrichmentError("native observation is not a directly captured replay")
        try:
            captured = datetime.fromisoformat(str(candidate.get("captured") or ""))
            if captured.tzinfo is None:
                captured = captured.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            armed = datetime.fromisoformat(current["created_at"])
            if armed.tzinfo is None or captured <= armed:
                raise ValueError("stale observation")
        except (KeyError, TypeError, ValueError) as exc:
            raise EnrichmentError("native observation predates its capture") from exc
        observation = {"candidate_id": candidate_id, "source_identity_observed": source_identity,
            "captured_at": captured.isoformat(), "media_resource_sha256": _sha256_text(resource),
            "source_accepted": False, "playback_window_closed": True}
        retained = current.get("native_unbound_media")
        if retained:
            # A further diagnosed backend repair must retain the original
            # observation, not replace it or manufacture media acceptance.
            if (retained.get("source_identity_observed") != source_identity
                or retained.get("media_resource_sha256") != observation["media_resource_sha256"]
                or retained.get("source_accepted") is not False
                or retained.get("playback_window_closed") is not True):
                raise EnrichmentError("native observation repair conflicts with retained media")
            try:
                repair_arm = datetime.fromisoformat(current["native_repair_armed_at"])
            except (KeyError, TypeError, ValueError) as exc:
                raise EnrichmentError("native observation repair arm is invalid") from exc
            if repair_arm.tzinfo is None or captured <= repair_arm:
                raise EnrichmentError("native observation repair requires fresh retained-media observation")
            observation = retained
        return self._replace_sniffer_for_repair(current, replacement_binary=replacement_binary,
            unbound_observation=observation)

    def _replace_sniffer_for_repair(
        self, current: dict[str, Any], *, replacement_binary: Path,
        unbound_observation: dict[str, Any] | None = None,
        preserve_native_arm: bool = False,
    ) -> dict[str, Any]:
        capture_job_id = current["job_id"]
        replacement = replacement_binary.resolve()
        installed = self.sniffer_binary.resolve()
        if replacement.parent != installed.parent or replacement == installed or not replacement.is_file():
            raise EnrichmentError("backend replacement path is invalid")
        pids = self._sniffer_pids()
        if len(pids) != 1:
            raise EnrichmentError("backend repair requires the exact singleton")
        if unbound_observation is not None:
            current = self.capture_store.transition(current, "native_observation_repair_claimed",
                native_unbound_media=unbound_observation)
        backup = installed.with_name(installed.name + ".pre-native-ticket-repair-" + _sha256_file(installed)[:12])
        if not backup.exists():
            shutil.copy2(installed, backup)
        self._disable_owned_capture_pac()
        os.kill(pids[0], signal.SIGINT)
        for _ in range(100):
            if not self._sniffer_pids():
                break
            time.sleep(0.1)
        validate_cleanup_evidence(self.cleanup_snapshot())
        os.replace(replacement, installed)
        fields = {"repaired_binary_sha256": _sha256_file(installed)}
        if not preserve_native_arm:
            fields["native_repair_armed_at"] = self._clock().isoformat(timespec="seconds")
        self.capture_store.transition(current, "native_backend_repaired", **fields)
        ready = self.start()
        if ready.get("capture_job_id") != capture_job_id:
            raise EnrichmentError("backend repair resumed another capture")
        return {"capture_job_id": capture_job_id, "status": "ready", "backup_binary": str(backup)}

    def restart_sniffer_for_claimed_native_transport_repair(self, capture_job_id: str, *, replacement_binary: Path) -> dict[str, Any]:
        """Retain an unexecuted download claim for an observed public VOD."""
        current = self.capture_store.latest(capture_job_id)
        if current is None or current.get("status") != "download_claimed" or current.get("download_task_id"):
            raise EnrichmentError("transport repair requires an unexecuted download claim")
        lineage = current.get("native_media_lineage") or {}
        finite = lineage.get("finite_playlist") or {}
        candidate = current.get("candidate") or {}
        if (lineage.get("method") != "native_v2_merchant_response" or finite.get("ended") is not True
            or finite.get("candidate_id") != candidate.get("id")
            or finite.get("media_resource_sha256") != lineage.get("media_resource_sha256")
            or not _SHA256.fullmatch(str(finite.get("response_sha256") or ""))):
            raise EnrichmentError("transport repair lacks exact ended native evidence")
        tasks = self.sniffer.tasks()
        if self._matching_tasks(current, tasks) or any(t.get("status") in {"running", "ready", "wait"} for t in tasks):
            raise EnrichmentError("existing provider task blocks transport-only repair")
        return self._replace_sniffer_for_repair(current, replacement_binary=replacement_binary, preserve_native_arm=True)

    def _verified_cleanup_replay(
        self, existing: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if existing is None:
            return None
        readback = self.cleanup_snapshot()
        try:
            validate_cleanup_evidence(readback)
        except EnrichmentError:
            return None
        return {**existing, "idempotent_replay": True, "cleanup_readback": readback}

    def cleanup_sniffer(self, *, capture_job_id: str) -> dict[str, Any]:
        from xiaocao.yangsheng.runtime import shared_shutdown_lease
        with shared_shutdown_lease(
            getattr(self.sniffer, "base_url", "http://127.0.0.1:2022"),
        ):
            return self._cleanup_shared_sniffer(capture_job_id=capture_job_id)

    def _cleanup_shared_sniffer(self, *, capture_job_id: str) -> dict[str, Any]:
        capture = self.capture_store.latest(capture_job_id) or {}
        revision = (capture.get("media_repair") or {}).get("revision")
        existing = self._event(
            "capture_cleanup_completed", capture_job_id=capture_job_id,
            media_repair_revision=revision,
        )
        replay = self._verified_cleanup_replay(existing)
        if replay is not None:
            return replay
        if revision:
            tasks = self.sniffer.tasks()
            own = [row for row in tasks if row.get("id") == capture.get("download_task_id")]
            meta = (own[0].get("meta") or {}) if len(own) == 1 else {}
            labels = meta.get("labels") or (meta.get("req") or {}).get("labels") or {}
            if (len(own) != 1 or own[0].get("status") != "done"
                or labels.get("media_repair_revision") != revision
                or labels.get("capture_id") != (capture.get("candidate") or {}).get("id")
                or any(row.get("status") in {"running", "ready", "wait"} for row in tasks)):
                raise EnrichmentError("repair cleanup lacks exact idle task binding")
        self._append(
            "capture_cleanup_claimed",
            status="cleanup_claimed",
            idempotency_key=_sha256_text("xiaocao-sniffer-cleanup"),
        )
        pids = self._sniffer_pids()
        if len(pids) > 1:
            raise EnrichmentError("multiple exact sniffer processes block cleanup")
        self._disable_owned_capture_pac()
        from xiaocao.yangsheng.runtime import drain_for_xiaocao_cleanup
        drain_for_xiaocao_cleanup(getattr(self.sniffer, "base_url", "http://127.0.0.1:2022"))
        if pids:
            os.kill(pids[0], signal.SIGINT)
            for _ in range(100):
                if not self._sniffer_pids():
                    break
                time.sleep(0.1)
        proof = self.cleanup_snapshot()
        proof["capture_job_id"] = capture_job_id
        validate_cleanup_evidence(proof)
        if revision:
            proof["media_repair_revision"] = revision
        proof_path = self.output_dir / "receipts" / (f"capture_cleanup-{revision}.json" if revision else "capture_cleanup.json")
        _atomic_json(proof_path, proof)
        return self._append(
            "capture_cleanup_completed",
            status="cleanup_completed",
            cleanup_evidence_path=str(proof_path),
            cleanup_evidence_sha256=_sha256_file(proof_path),
            **proof,
        )

    def cancel_capture_wait(self, capture_job_id: str) -> dict[str, Any]:
        from xiaocao.yangsheng.runtime import shared_shutdown_lease
        with shared_shutdown_lease(
            getattr(self.sniffer, "base_url", "http://127.0.0.1:2022"),
        ):
            return self._cancel_shared_capture_wait(capture_job_id)

    def _cancel_shared_capture_wait(self, capture_job_id: str) -> dict[str, Any]:
        """Stop an idle capture wait without claiming completed-media cleanup."""
        capture = self.capture_store.latest(capture_job_id)
        if capture is None:
            raise EnrichmentError("capture job does not exist")
        if capture.get("status") != "awaiting_capture":
            raise EnrichmentError("only an idle capture wait can be cancelled")
        existing = self._event(
            "capture_wait_cancelled",
            capture_job_id=capture_job_id,
        )
        replay = self._verified_cleanup_replay(existing)
        if replay is not None:
            return replay
        detected = self.capture_store.detect_capture(
            capture,
            self.sniffer.candidates(),
        )
        if detected is not None:
            raise EnrichmentError(
                "new capture candidate detected; resume the capture instead"
            )
        self._append(
            "capture_wait_cancel_claimed",
            status="wait_cancel_claimed",
            capture_job_id=capture_job_id,
            idempotency_key=_sha256_text(f"capture-wait-cancel:{capture_job_id}"),
        )
        pids = self._sniffer_pids()
        if len(pids) > 1:
            raise EnrichmentError("multiple exact sniffer processes block cleanup")
        self._disable_owned_capture_pac()
        from xiaocao.yangsheng.runtime import drain_for_xiaocao_cleanup
        drain_for_xiaocao_cleanup(getattr(self.sniffer, "base_url", "http://127.0.0.1:2022"))
        if pids:
            os.kill(pids[0], signal.SIGINT)
            for _ in range(100):
                if not self._sniffer_pids():
                    break
                time.sleep(0.1)
        proof = self.cleanup_snapshot()
        proof["capture_job_id"] = capture_job_id
        validate_cleanup_evidence(proof)
        proof_path = self.output_dir / "receipts" / "capture_wait_cancelled.json"
        _atomic_json(proof_path, proof)
        return self._append(
            "capture_wait_cancelled",
            status="wait_cancelled",
            cleanup_evidence_path=str(proof_path),
            cleanup_evidence_sha256=_sha256_file(proof_path),
            next="run_new_capture",
            idempotent_replay=False,
            **proof,
        )

    def _publish_handoff(
        self,
        *,
        capture_job_id: str,
        media: dict[str, Any],
        netdisk: dict[str, Any],
    ) -> dict[str, Any]:
        existing = self._event(
            "cloud_handoff_published",
            capture_job_id=capture_job_id, media_sha256=media["media_sha256"],
        )
        if existing is not None:
            return {**existing, "idempotent_replay": True}
        claim = self._append(
            "cloud_handoff_claimed",
            status="handoff_claimed",
            capture_job_id=capture_job_id,
            media_sha256=media["media_sha256"],
            netdisk_job_id=netdisk["job_id"],
            idempotency_key=_sha256_text(
                f"handoff:{capture_job_id}:{netdisk['job_id']}"
            ),
        )
        handoff_id = str(claim["idempotency_key"])
        media_basename = str(media["media_basename"])
        netdisk_directory = "/课程/自己的课/小草"
        netdisk_path = f"{netdisk_directory}/{media_basename}"
        snapshot = {
            "schema_version": 1,
            "status": "video_ready",
            "provider": "baidu_consumer_page",
            "job_id": netdisk["job_id"],
            "netdisk_directory": netdisk_directory,
            "netdisk_path": netdisk_path,
            "video_basename": media_basename,
            "video_sha256": media["media_sha256"],
            "video_sha256_kind": "content_sha256",
            "video_size_bytes": media["media_size_bytes"],
            "video_duration_seconds": media["media_duration_seconds"],
            "source_mode": "cloud_handoff",
            "large_payload_local_bytes": 0,
            "handoff_id": handoff_id,
        }
        handoff = {
            "schema_version": 2,
            "source": "xiaocao",
            "author": "小草",
            "handoff_id": handoff_id,
            "capture_job_id": capture_job_id,
            "live_id": media["live_id"],
            "captured_at": media["captured_at"],
            "media_basename": media_basename,
            "media_sha256": media["media_sha256"],
            "media_size_bytes": media["media_size_bytes"],
            "media_duration_seconds": media["media_duration_seconds"],
            "netdisk_job_id": netdisk["job_id"],
            "cloud_reference": f"baidu:{netdisk_path}",
            "provider": "baidu_consumer_page",
            "large_payload_local_bytes": 0,
            "published_at": self._clock().isoformat(timespec="seconds"),
            "netdisk_job_snapshot": snapshot,
            "netdisk_job_snapshot_sha256": _sha256_text(_canonical(snapshot)),
        }
        capture = self.capture_store.latest(capture_job_id) or {}
        recorded_binding = capture.get('recorded_replay_binding') or {}
        if recorded_binding:
            handoff.update(recorded_resource_id=recorded_binding['recording']['resource_id'],
                recorded_media_file_id=recorded_binding['media_file_id'],
                acquisition_method='authorized_recorded_course_web')
            if recorded_binding.get('manual_authorization_sha256'):
                handoff.update(recorded_source_file_name=recorded_binding['manual_recorded_file_name'],
                               recorded_authorization_sha256=recorded_binding['manual_authorization_sha256'])
        if capture.get("recorded_parts"):
            from .recorded_parts import handoff_parts
            handoff["recorded_parts"] = handoff_parts(capture)
        if capture.get("source_published_at"):
            dated_media = re.match(r"^(\d{8})\s", media_basename)
            if dated_media:
                media_day = datetime.strptime(dated_media.group(1), "%Y%m%d").date().isoformat()
                if media_day != capture.get("source_event_date"):
                    raise EnrichmentError("native video date conflicts with original message date")
            handoff.update({key: capture[key] for key in (
                "source_published_at", "source_event_date", "source_subscription_id", "source_message_sha256")})
            handoff["source_event_date_precision"] = "day"
            handoff["source_time_basis"] = "original_wechat_message"
            source_publication_time(handoff)
        if capture.get("source_catalogue"):
            source = capture["source_catalogue"]
            if recorded_binding.get("catalogue_source") != source:
                raise EnrichmentError("capture and recorded proof catalogue provenance differ")
            if not media_basename.startswith(source["source_event_date"].replace("-", "") + " "):
                raise EnrichmentError("video basename date differs from course catalogue")
            handoff.update(
                source_catalogue=source, source_subscription_id=capture["source_subscription_id"],
                source_event_date=source["source_event_date"], source_event_date_precision="day",
                source_time_basis="catalogue_observed_at",
            )
            catalogue_handoff_source(handoff)
        handoff["handoff_sha256"] = _sha256_text(_canonical(handoff))
        revision = (capture.get("media_repair") or {}).get("revision")
        path = self.output_dir / "handoffs" / (f"{capture_job_id}-{revision}.json" if revision else f"{capture_job_id}.json")
        _atomic_json(path, handoff)
        return self._append(
            "cloud_handoff_published",
            status="handoff_published",
            capture_job_id=capture_job_id,
            live_id=media["live_id"],
            media_sha256=media["media_sha256"],
            netdisk_job_id=netdisk["job_id"],
            handoff_path=str(path),
            handoff_sha256=_sha256_file(path),
            handoff_claim_idempotency_key=claim["idempotency_key"],
            coordinator_large_payload_local_bytes=0,
            next="coordinator",
        )

    def _advance_imported_handoff(
        self,
        handoff: dict[str, Any],
        *,
        opencli_session: str,
        opencli_profile: str | None,
        audit_path: Path | str | None,
        bundle_path: Path | str | None,
        sender: Callable[[str, str], dict[str, Any]] | None,
    ) -> dict[str, Any]:
        capture_job_id = str(handoff["capture_job_id"])
        netdisk_job_id = str(handoff["netdisk_job_id"])
        state = self.netdisk.status(netdisk_job_id)
        if state.get("status") not in {"transcript_captured", "verified", "decided"}:
            state = self.netdisk.advance_opencli(
                netdisk_job_id,
                session=opencli_session,
                profile=opencli_profile,
            )
        if catalogue_handoff_source(handoff) and state.get("status") in {"verified", "decided"}:
            return {
                "event": "catalogue_recording_archive_ready",
                "status": "verified",
                "capture_job_id": capture_job_id,
                "source_event_date": handoff["source_event_date"],
                "next": "publication_time_evidence_required",
            }
        if state.get("status") == "transcript_captured":
            if audit_path is None:
                return {
                    "event": "xiaocao_live_audit_input_required",
                    "status": "transcript_captured",
                    "scope": "post_handoff",
                    "capture_job_id": capture_job_id,
                    "netdisk_job_id": netdisk_job_id,
                    "transcript_path": state["transcript_path"],
                    "transcript_sha256": state["transcript_sha256"],
                    "video_sha256": state["video_sha256"],
                    "next": "provide_audit_path",
                }
            state = self.netdisk.verify_transcript(
                netdisk_job_id,
                audit_path=audit_path,
            )
        if state.get("status") == "verified":
            if bundle_path is None:
                return {
                    "event": "xiaocao_live_analysis_input_required",
                    "status": "verified",
                    "scope": "post_handoff",
                    "author": "小草",
                    "author_profile": semantic_author_profile("小草"),
                    "capture_job_id": capture_job_id,
                    "netdisk_job_id": netdisk_job_id,
                    "transcript_path": state["transcript_path"],
                    "transcript_sha256": state["transcript_sha256"],
                    "required_coverage_rows": sorted(REQUIRED_COVERAGE_ROWS),
                    "investment_claim_extraction": build_claim_extraction_request(
                        state["transcript_path"],
                        evidence_sha256=str(state["transcript_sha256"]),
                    ),
                    "next": "provide_bundle_path",
                }
            validate_decision_bundle(
                bundle_path,
                transcript_path=Path(state["transcript_path"]),
                transcript_sha256=str(state["transcript_sha256"]),
            )
            if sender is None:
                raise EnrichmentError("Ticket 03 decision sender is required")
            state = self.netdisk.decide(
                netdisk_job_id,
                bundle_path=bundle_path,
                decision_output_dir=self.decision_output,
                sender=sender,
                pipeline=self._daily_publication_pipeline(handoff, state),
            )
        if state.get("status") == "decided" and bundle_path is not None:
            requested_bundle = Path(bundle_path).expanduser().resolve()
            requested_bundle_sha = _sha256_file(requested_bundle)
            has_daily_terminal = self._has_daily_terminal(state)
            current_bundle = _read_json(state["decision_bundle_path"])
            reconciliation = current_bundle.get(
                "post_handoff_publication_reconciliation"
            )
            requested_is_reconciliation_source = (
                has_daily_terminal
                and isinstance(reconciliation, dict)
                and reconciliation.get("source_bundle_sha256")
                == requested_bundle_sha
            )
            if (
                requested_bundle_sha != state.get("decision_bundle_sha256")
                and not requested_is_reconciliation_source
            ):
                validate_decision_bundle(
                    requested_bundle,
                    transcript_path=Path(state["transcript_path"]),
                    transcript_sha256=str(state["transcript_sha256"]),
                )
                if sender is None:
                    raise EnrichmentError(
                        "Ticket 03 decision revision sender is required"
                    )
                state = self.netdisk.decide(
                    netdisk_job_id,
                    bundle_path=requested_bundle,
                    decision_output_dir=self.decision_output,
                    sender=sender,
                    pipeline=self._daily_publication_pipeline(handoff, state),
                )
            elif not has_daily_terminal:
                if sender is None:
                    raise EnrichmentError(
                        "Ticket 03 publication reconciliation sender is required"
                    )
                reconciliation_bundle = self._publication_reconciliation_bundle(
                    requested_bundle,
                    state=state,
                )
                validate_decision_bundle(
                    reconciliation_bundle,
                    transcript_path=Path(state["transcript_path"]),
                    transcript_sha256=str(state["transcript_sha256"]),
                )
                state = self.netdisk.decide(
                    netdisk_job_id,
                    bundle_path=reconciliation_bundle,
                    decision_output_dir=self.decision_output,
                    sender=sender,
                    pipeline=self._daily_publication_pipeline(handoff, state),
                    reconcile_daily_terminal=True,
                )
        if state.get("status") != "decided":
            return {
                "event": "xiaocao_live_coordinator_pending",
                "status": state.get("status"),
                "scope": "post_handoff",
                "capture_job_id": capture_job_id,
                "netdisk_job_id": netdisk_job_id,
                "coordinator_large_payload_local_bytes": 0,
                "next": "rerun_coordinator",
            }
        decided = self._event(
            "xiaocao_live_handoff_decided",
            capture_job_id=capture_job_id,
        )
        if decided is None:
            self._append(
                "xiaocao_live_handoff_decided",
                status="decided",
                scope="post_handoff",
                capture_job_id=capture_job_id,
                live_id=str(handoff.get("live_id") or ""),
                media_sha256=str(handoff["media_sha256"]),
                handoff_id=str(handoff["handoff_id"]),
                netdisk_job_id=netdisk_job_id,
                transcript_sha256=state["transcript_sha256"],
                decision_result_sha256=state["decision_result_sha256"],
                coordinator_large_payload_local_bytes=0,
                next="acceptance_audit",
            )
        elif (
            decided.get("decision_result_sha256")
            != state.get("decision_result_sha256")
        ):
            self._append(
                "xiaocao_live_handoff_decision_revised",
                status="decided",
                scope="post_handoff",
                capture_job_id=capture_job_id,
                live_id=str(handoff.get("live_id") or ""),
                media_sha256=str(handoff["media_sha256"]),
                handoff_id=str(handoff["handoff_id"]),
                netdisk_job_id=netdisk_job_id,
                transcript_sha256=state["transcript_sha256"],
                decision_result_sha256=state["decision_result_sha256"],
                coordinator_large_payload_local_bytes=0,
                next="acceptance_audit",
            )
        return self._audit_imported_acceptance(capture_job_id, handoff)

    def advance(
        self,
        capture_job_id: str,
        *,
        opencli_session: str,
        opencli_profile: str | None = None,
        audit_path: Path | str | None = None,
        bundle_path: Path | str | None = None,
        sender: Callable[[str, str], dict[str, Any]] | None = None,
        recorded_media_url: str | None = None,
    ) -> dict[str, Any]:
        capture = self.capture_store.latest(capture_job_id)
        if capture is None:
            imported_handoff = self._imported_handoff(capture_job_id)
            if imported_handoff is None:
                raise EnrichmentError("capture job does not exist")
            return self._advance_imported_handoff(
                imported_handoff,
                opencli_session=opencli_session,
                opencli_profile=opencli_profile,
                audit_path=audit_path,
                bundle_path=bundle_path,
                sender=sender,
            )
        if capture.get("status") != "downloaded":
            capture = self.advance_capture(
                capture_job_id,
                recorded_media_url=recorded_media_url,
            )
            if capture.get("status") != "downloaded":
                pending = {
                    "event": "xiaocao_live_pending",
                    "status": capture.get("status"),
                    "capture_job_id": capture_job_id,
                    "next": "rerun",
                }
                if capture.get("source_job_status"):
                    pending["source_job_status"] = capture["source_job_status"]
                return pending
        from .xiaocao_handoff_cleanup import uploaded_media_after_local_cleanup

        archived = uploaded_media_after_local_cleanup(self, capture_job_id)
        media = archived[0] if archived else self.validate_media(capture_job_id)
        handoff = self._event(
            "cloud_handoff_published",
            capture_job_id=capture_job_id, media_sha256=media["media_sha256"],
        )
        cleanup = self._event(
            "capture_cleanup_completed",
            capture_job_id=capture_job_id,
            media_repair_revision=(capture.get("media_repair") or {}).get("revision"),
        )
        if cleanup is None:
            cleanup = self.cleanup_sniffer(capture_job_id=capture_job_id)
        elif handoff is None and archived is None:
            # The shared singleton might now serve another capture. Recheck
            # old evidence passively; do not stop that process on this ID's behalf.
            cleanup = self._verified_cleanup_replay(cleanup)
            if cleanup is None:
                raise EnrichmentDiagnosticError(
                    "historical capture cleanup requires current same-item reconciliation",
                    category="contract_error", code="capture_cleanup_readback_required",
                    stage="compressed_capture",
                )
        validate_cleanup_evidence(cleanup)
        if handoff is None:
            netdisk = archived[1] if archived else self.netdisk.prepare(media["media_path"])
            if str(netdisk.get("status") or "") not in _TERMINAL_NETDISK:
                netdisk = self.netdisk.advance_opencli(
                    netdisk["job_id"],
                    session=opencli_session,
                    profile=opencli_profile,
                )
            if str(netdisk.get("status") or "") not in _TERMINAL_NETDISK:
                return {
                    "event": "xiaocao_live_upload_pending",
                    "status": netdisk.get("status"),
                    "capture_job_id": capture_job_id,
                    "netdisk_job_id": netdisk["job_id"],
                    "next": "rerun_broadband",
                    **({"upload_observation": netdisk["upload_observation"]}
                       if netdisk.get("upload_observation") else {}),
                }
            handoff = self._publish_handoff(
                capture_job_id=capture_job_id,
                media=media,
                netdisk=netdisk,
            )
            return handoff
        netdisk_job_id = str(handoff["netdisk_job_id"])
        state = self.netdisk.status(netdisk_job_id)
        if state.get("status") not in {"transcript_captured", "verified", "decided"}:
            state = self.netdisk.advance_opencli(
                netdisk_job_id,
                session=opencli_session,
                profile=opencli_profile,
            )
        if state.get("status") == "transcript_captured":
            if audit_path is None:
                return {
                    "event": "xiaocao_live_audit_input_required",
                    "status": "transcript_captured",
                    "capture_job_id": capture_job_id,
                    "netdisk_job_id": netdisk_job_id,
                    "transcript_path": state["transcript_path"],
                    "transcript_sha256": state["transcript_sha256"],
                    "video_sha256": state["video_sha256"],
                    "next": "provide_audit_path",
                }
            state = self.netdisk.verify_transcript(
                netdisk_job_id,
                audit_path=audit_path,
            )
        if state.get("status") == "verified":
            if bundle_path is None:
                return {
                    "event": "xiaocao_live_analysis_input_required",
                    "status": "verified",
                    "author": "小草",
                    "author_profile": semantic_author_profile("小草"),
                    "capture_job_id": capture_job_id,
                    "netdisk_job_id": netdisk_job_id,
                    "transcript_path": state["transcript_path"],
                    "transcript_sha256": state["transcript_sha256"],
                    "required_coverage_rows": sorted(REQUIRED_COVERAGE_ROWS),
                    "investment_claim_extraction": (
                        build_claim_extraction_request(
                            state["transcript_path"],
                            evidence_sha256=str(state["transcript_sha256"]),
                        )
                    ),
                    "next": "provide_bundle_path",
                }
            validate_decision_bundle(
                bundle_path,
                transcript_path=Path(state["transcript_path"]),
                transcript_sha256=str(state["transcript_sha256"]),
            )
            if sender is None:
                raise EnrichmentError("Ticket 03 decision sender is required")
            state = self.netdisk.decide(
                netdisk_job_id,
                bundle_path=bundle_path,
                decision_output_dir=self.decision_output,
                sender=sender,
            )
        if state.get("status") == "decided" and bundle_path is not None:
            requested_bundle = Path(bundle_path).expanduser().resolve()
            requested_bundle_sha = _sha256_file(requested_bundle)
            if requested_bundle_sha != state.get("decision_bundle_sha256"):
                validate_decision_bundle(
                    requested_bundle,
                    transcript_path=Path(state["transcript_path"]),
                    transcript_sha256=str(state["transcript_sha256"]),
                )
                if sender is None:
                    raise EnrichmentError(
                        "Ticket 03 decision revision sender is required"
                    )
                state = self.netdisk.decide(
                    netdisk_job_id,
                    bundle_path=requested_bundle,
                    decision_output_dir=self.decision_output,
                    sender=sender,
                )
        if state.get("status") != "decided":
            return {
                "event": "xiaocao_live_coordinator_pending",
                "status": state.get("status"),
                "capture_job_id": capture_job_id,
                "netdisk_job_id": netdisk_job_id,
                "coordinator_large_payload_local_bytes": 0,
                "next": "rerun_coordinator",
            }
        decided = next(
            (
                row
                for row in reversed(self.events())
                if row.get("capture_job_id") == capture_job_id
                and row.get("event")
                in {
                    "xiaocao_live_decided",
                    "xiaocao_live_decision_revised",
                }
            ),
            None,
        )
        if decided is None:
            decided = self._append(
                "xiaocao_live_decided",
                status="decided",
                capture_job_id=capture_job_id,
                live_id=media["live_id"],
                media_sha256=media["media_sha256"],
                netdisk_job_id=netdisk_job_id,
                transcript_sha256=state["transcript_sha256"],
                decision_result_sha256=state["decision_result_sha256"],
                coordinator_large_payload_local_bytes=0,
                next="acceptance_audit",
            )
        elif (
            decided.get("decision_result_sha256")
            != state.get("decision_result_sha256")
        ):
            decided = self._append(
                "xiaocao_live_decision_revised",
                status="decided",
                capture_job_id=capture_job_id,
                live_id=media["live_id"],
                media_sha256=media["media_sha256"],
                netdisk_job_id=netdisk_job_id,
                transcript_sha256=state["transcript_sha256"],
                decision_result_sha256=state["decision_result_sha256"],
                coordinator_large_payload_local_bytes=0,
                next="acceptance_audit",
            )
        return self.audit_acceptance(capture_job_id)

    def _audit_imported_acceptance(
        self,
        capture_job_id: str,
        handoff: dict[str, Any],
    ) -> dict[str, Any]:
        """Audit only the remote-owned side of one immutable handoff."""
        existing = self._event(
            "xiaocao_live_handoff_acceptance_ready",
            capture_job_id=capture_job_id,
        )
        netdisk_job_id = str(handoff.get("netdisk_job_id") or "")
        netdisk_state = self.netdisk.status(netdisk_job_id)
        if (
            existing is not None
            and existing.get("decision_result_sha256")
            == netdisk_state.get("decision_result_sha256")
        ):
            return {**existing, "idempotent_replay": True}

        transcript_path = Path(
            str(netdisk_state.get("transcript_path") or "")
        ).expanduser().resolve()
        transcript_sha = str(netdisk_state.get("transcript_sha256") or "")
        transcript_characters = int(
            netdisk_state.get("transcript_character_count") or 0
        )
        if (
            netdisk_state.get("status") != "decided"
            or netdisk_state.get("video_sha256") != handoff.get("media_sha256")
            or not transcript_path.is_file()
            or not _SHA256.fullmatch(transcript_sha)
            or _sha256_file(transcript_path) != transcript_sha
            or transcript_characters < 1000
            or int(netdisk_state.get("ai_note_template_no") or -1) != 1
            or not str(netdisk_state.get("ai_note_triggered_at") or "").strip()
            or netdisk_state.get("ai_note_completion_required") is not False
        ):
            raise EnrichmentError(
                "Ticket 03 remote transcript or AI-note proof is incomplete"
            )

        bundle_path = Path(
            str(netdisk_state.get("decision_bundle_path") or "")
        ).expanduser().resolve()
        if (
            not bundle_path.is_file()
            or _sha256_file(bundle_path)
            != netdisk_state.get("decision_bundle_sha256")
        ):
            raise EnrichmentError("Ticket 03 remote decision bundle receipt changed")
        bundle = validate_decision_bundle(
            bundle_path,
            transcript_path=transcript_path,
            transcript_sha256=transcript_sha,
        )
        bundle_item = bundle["items"][0]

        result_path = Path(
            str(netdisk_state.get("decision_result_path") or "")
        ).expanduser().resolve()
        if (
            not result_path.is_file()
            or _sha256_file(result_path)
            != netdisk_state.get("decision_result_sha256")
        ):
            raise EnrichmentError("Ticket 03 remote decision result receipt changed")
        decision_result = _read_json(result_path)
        result_items = decision_result.get("items")
        if (
            not isinstance(result_items, list)
            or len(result_items) != 1
            or not isinstance(result_items[0], dict)
        ):
            raise EnrichmentError("Ticket 03 remote decision result is incomplete")
        result_item = result_items[0]
        if (
            not isinstance(result_item.get("claims"), list)
            or not result_item.get("claims")
            or not str(result_item.get("synthesis") or "").strip()
            or not isinstance(result_item.get("market_validation"), dict)
            or not isinstance(result_item.get("market_outlook"), dict)
            or not isinstance(result_item.get("household_recommendation"), dict)
        ):
            raise EnrichmentError(
                "Ticket 03 remote judgment or advice layer is missing"
            )

        household = netdisk_state.get("household_notification")
        book = netdisk_state.get("book_kol_us")
        if (
            not _legal_household_terminal(household)
            or not isinstance(book, dict)
            or book.get("book") != "KOL-US"
            or book.get("paper_only") is not True
            or book.get("status") not in {"filled", "no_trade"}
            or not _SHA256.fullmatch(str(book.get("idempotency_key") or ""))
            or (
                book.get("status") == "no_trade"
                and not str(book.get("reason") or "").strip()
            )
        ):
            raise EnrichmentError("Ticket 03 remote dual-output receipts are incomplete")
        assert isinstance(household, dict)
        publication_report = None
        content_value = bundle_item.get("content_value") or {}
        if (
            content_value.get("status") == "promoted"
            or isinstance(result_item.get("daily_terminal"), dict)
            or household.get("status") == "suppressed"
        ):
            publication_report = _validate_daily_publication_terminal(
                result_item,
                household_status=str(household["status"]),
            )

        netdisk_events = [
            row
            for row in self.netdisk.store.read()
            if row.get("job_id") == netdisk_job_id
        ]
        decision_events = _read_jsonl(self.decision_output / "events.jsonl")
        notification_key = str(household["idempotency_key"])
        book_key = str(book["idempotency_key"])
        notification_claims = [
            row
            for row in decision_events
            if row.get("event") == "notification_send_claimed"
            and row.get("idempotency_key") == notification_key
        ]
        notification_aliases = [
            row
            for row in decision_events
            if row.get("event")
            == "notification_transport_content_alias_validated"
            and row.get("idempotency_key") == notification_key
        ]
        notification_receipts = [
            row
            for row in decision_events
            if row.get("event") == "notification_delivered"
            and row.get("idempotency_key") == notification_key
        ]
        notification_is_delivered = household.get("status") == "delivered"
        notification_terminal_count = (
            len(notification_receipts) if notification_is_delivered else 1
        )
        paper_rows = [
            row
            for row in _read_jsonl(
                self.decision_output / "book_kol_us" / "decisions.jsonl"
            )
            if row.get("idempotency_key") == book_key
        ]
        side_effect_counts = {
            "handoff_import": sum(
                row.get("event") == "cloud_handoff_imported"
                and row.get("capture_job_id") == capture_job_id
                for row in self.events()
            ),
            "transcript_request": sum(
                row.get("event") == "netdisk_transcript_requested"
                for row in netdisk_events
            ),
            "ai_note_request": sum(
                row.get("event") == "netdisk_ai_note_triggered"
                for row in netdisk_events
            ),
            "household_notification": notification_terminal_count,
            "book_kol_us": len(paper_rows),
        }
        if (
            side_effect_counts
            != {
                "handoff_import": 1,
                "transcript_request": 1,
                "ai_note_request": 1,
                "household_notification": 1,
                "book_kol_us": 1,
            }
            or len(notification_claims) > 1
            or len(notification_aliases) > 1
            or (
                notification_is_delivered
                and not (notification_claims or notification_aliases)
            )
            or (
                not notification_is_delivered
                and bool(
                    notification_claims
                    or notification_aliases
                    or notification_receipts
                )
            )
            or sum(
                row.get("event") == "netdisk_decisions_completed"
                for row in netdisk_events
            )
            != 1
        ):
            raise EnrichmentError(
                "Ticket 03 remote side effects are not exactly once"
            )

        handoff_event = self._event(
            "cloud_handoff_imported",
            capture_job_id=capture_job_id,
        )
        assert handoff_event is not None
        acceptance = {
            "schema_version": 1,
            "ticket": "03-xiaocao-live-to-decisions",
            "scope": "post_handoff",
            "status": "completed",
            "completion_basis": "deterministic_receipts",
            "upstream_attestation": {
                "capture_job_id": capture_job_id,
                "live_id": handoff.get("live_id"),
                "handoff_id": handoff["handoff_id"],
                "handoff_self_sha256": handoff["handoff_sha256"],
                "media_basename": handoff["media_basename"],
                "media_sha256": handoff["media_sha256"],
                "media_size_bytes": handoff["media_size_bytes"],
                "media_duration_seconds": handoff["media_duration_seconds"],
                "cloud_reference": handoff["cloud_reference"],
                "large_payload_local_bytes": 0,
            },
            "enrichment": {
                "provider": netdisk_state.get("provider"),
                "netdisk_job_id": netdisk_job_id,
                "transcript_sha256": transcript_sha,
                "transcript_character_count": transcript_characters,
                "audit_sha256": netdisk_state.get("audit_sha256"),
                "ai_note_template_no": 1,
                "ai_note_completion_required": False,
                "decision_bundle_sha256": netdisk_state.get(
                    "decision_bundle_sha256"
                ),
                "decision_result_sha256": netdisk_state.get(
                    "decision_result_sha256"
                ),
            },
            "decision_quality": {
                "decision_status": bundle_item["decision_status"],
                "knowledge_status": bundle_item["knowledge_status"],
                "market_first": True,
                "source_claims_separate_from_system_judgment": True,
                "current_market_validation_separate": True,
                "trade_information_coverage": bundle_item[
                    "trade_information_coverage"
                ],
            },
            "outputs": {
                "gray_report_status": (
                    "published" if publication_report else None
                ),
                "gray_report_url": (
                    publication_report.get("detail_url")
                    if publication_report
                    else None
                ),
                "gray_report_receipt": (
                    publication_report.get("receipt")
                    if publication_report
                    else None
                ),
                "household_status": household["status"],
                "household_reason": household.get("reason"),
                "household_advisory_only": True,
                "household_idempotency_key": notification_key,
                "book": "KOL-US",
                "book_paper_only": True,
                "book_status": book["status"],
                "book_no_trade_reason": (
                    str(book.get("reason") or "")
                    if book["status"] == "no_trade"
                    else None
                ),
                "book_idempotency_key": book_key,
            },
            "side_effect_counts": side_effect_counts,
            "rerun_external_side_effect_count": 0,
            "created_at": self._clock().isoformat(timespec="seconds"),
        }
        acceptance_path = (
            self.output_dir
            / "acceptance"
            / f"{capture_job_id}.post-handoff.json"
        )
        _atomic_json(acceptance_path, acceptance)
        return self._append(
            "xiaocao_live_handoff_acceptance_ready",
            status="completed",
            completion_basis="deterministic_receipts",
            scope="post_handoff",
            capture_job_id=capture_job_id,
            live_id=str(handoff.get("live_id") or ""),
            media_sha256=str(handoff["media_sha256"]),
            handoff_id=str(handoff["handoff_id"]),
            handoff_file_sha256=handoff_event["handoff_file_sha256"],
            netdisk_job_id=netdisk_job_id,
            transcript_sha256=transcript_sha,
            decision_result_sha256=netdisk_state["decision_result_sha256"],
            acceptance_evidence_path=str(acceptance_path),
            acceptance_evidence_sha256=_sha256_file(acceptance_path),
            new_external_side_effect_count=0,
            idempotent_replay=False,
            next="none",
        )

    def audit_acceptance(self, capture_job_id: str) -> dict[str, Any]:
        """Prove the completed real chain without replaying any side effect."""
        imported_handoff = self._imported_handoff(capture_job_id)
        if (
            self.capture_store.latest(capture_job_id) is None
            and imported_handoff is not None
        ):
            return self._audit_imported_acceptance(
                capture_job_id,
                imported_handoff,
            )
        existing = self._event(
            "xiaocao_live_acceptance_ready",
            capture_job_id=capture_job_id,
        )
        if existing is not None:
            existing_netdisk_job_id = str(
                existing.get("netdisk_job_id") or ""
            )
            if existing_netdisk_job_id:
                current_netdisk = self.netdisk.status(
                    existing_netdisk_job_id
                )
                if (
                    existing.get("decision_result_sha256")
                    == current_netdisk.get("decision_result_sha256")
                ):
                    return {**existing, "idempotent_replay": True}
        decided = self._event(
            "xiaocao_live_decided",
            capture_job_id=capture_job_id,
        )
        if decided is None:
            raise EnrichmentError("Ticket 03 real chain has not reached decisions")

        media = self.validate_media(capture_job_id)
        cleanup = self._event(
            "capture_cleanup_completed",
            capture_job_id=capture_job_id,
        )
        handoff_event = self._event(
            "cloud_handoff_published",
            capture_job_id=capture_job_id,
        )
        if cleanup is None or handoff_event is None:
            raise EnrichmentError("Ticket 03 cleanup or handoff receipt is missing")
        validate_cleanup_evidence(cleanup)
        if cleanup.get("capture_job_id") != capture_job_id:
            raise EnrichmentError("Ticket 03 cleanup is bound to another capture")

        cleanup_path = Path(
            str(cleanup.get("cleanup_evidence_path") or "")
        ).expanduser().resolve()
        handoff_path = Path(
            str(handoff_event.get("handoff_path") or "")
        ).expanduser().resolve()
        if (
            not cleanup_path.is_file()
            or _sha256_file(cleanup_path)
            != cleanup.get("cleanup_evidence_sha256")
            or not handoff_path.is_file()
            or _sha256_file(handoff_path) != handoff_event.get("handoff_sha256")
        ):
            raise EnrichmentError("Ticket 03 local receipt hash changed")
        handoff = _read_json(handoff_path)
        handoff_self_hash = str(handoff.get("handoff_sha256") or "")
        handoff_without_hash = dict(handoff)
        handoff_without_hash.pop("handoff_sha256", None)
        if (
            handoff.get("capture_job_id") != capture_job_id
            or handoff.get("live_id") != media.get("live_id")
            or handoff.get("media_sha256") != media.get("media_sha256")
            or handoff.get("large_payload_local_bytes") != 0
            or handoff_event.get("coordinator_large_payload_local_bytes") != 0
            or "media_path" in handoff
            or "video_path" in handoff
            or handoff_self_hash != _sha256_text(_canonical(handoff_without_hash))
        ):
            raise EnrichmentError("Ticket 03 lightweight handoff is invalid")

        netdisk_job_id = str(handoff.get("netdisk_job_id") or "")
        netdisk_state = self.netdisk.status(netdisk_job_id)
        netdisk_events = [
            row
            for row in self.netdisk.store.read()
            if row.get("job_id") == netdisk_job_id
        ]
        browser_events = [
            row
            for row in netdisk_events
            if row.get("event")
            in {
                "netdisk_browser_liveness_ready",
                "netdisk_upload_claimed",
                "netdisk_video_ready",
            }
        ]
        if not browser_events:
            raise EnrichmentError("Ticket 03 browser chronology is missing")
        cleanup_at = _evidence_time(
            cleanup.get("observed_at"),
            field="cleanup.observed_at",
        )
        first_browser_at = min(
            _evidence_time(row.get("updated_at"), field="netdisk.updated_at")
            for row in browser_events
        )
        if cleanup_at > first_browser_at:
            raise EnrichmentError(
                "Ticket 03 Netdisk action began before capture cleanup completed"
            )

        transcript_path = Path(
            str(netdisk_state.get("transcript_path") or "")
        ).expanduser().resolve()
        transcript_sha = str(netdisk_state.get("transcript_sha256") or "")
        transcript_characters = int(
            netdisk_state.get("transcript_character_count") or 0
        )
        if (
            netdisk_state.get("status") != "decided"
            or netdisk_state.get("video_sha256") != media.get("media_sha256")
            or not transcript_path.is_file()
            or not _SHA256.fullmatch(transcript_sha)
            or _sha256_file(transcript_path) != transcript_sha
            or transcript_characters < 1000
            or int(netdisk_state.get("ai_note_template_no") or -1) != 1
            or not str(netdisk_state.get("ai_note_triggered_at") or "").strip()
            or netdisk_state.get("ai_note_completion_required") is not False
        ):
            raise EnrichmentError(
                "Ticket 03 transcript or independent AI-note proof is incomplete"
            )

        bundle_path = Path(
            str(netdisk_state.get("decision_bundle_path") or "")
        ).expanduser().resolve()
        if (
            not bundle_path.is_file()
            or _sha256_file(bundle_path)
            != netdisk_state.get("decision_bundle_sha256")
        ):
            raise EnrichmentError("Ticket 03 decision bundle receipt changed")
        bundle = validate_decision_bundle(
            bundle_path,
            transcript_path=transcript_path,
            transcript_sha256=transcript_sha,
        )
        bundle_item = bundle["items"][0]

        result_path = Path(
            str(netdisk_state.get("decision_result_path") or "")
        ).expanduser().resolve()
        if (
            not result_path.is_file()
            or _sha256_file(result_path)
            != netdisk_state.get("decision_result_sha256")
        ):
            raise EnrichmentError("Ticket 03 decision result receipt changed")
        decision_result = _read_json(result_path)
        result_items = decision_result.get("items")
        if (
            not isinstance(result_items, list)
            or len(result_items) != 1
            or not isinstance(result_items[0], dict)
        ):
            raise EnrichmentError("Ticket 03 decision result is incomplete")
        result_item = result_items[0]
        if (
            not isinstance(result_item.get("claims"), list)
            or not result_item.get("claims")
            or not str(result_item.get("synthesis") or "").strip()
            or not isinstance(result_item.get("market_validation"), dict)
            or not isinstance(result_item.get("market_outlook"), dict)
            or not isinstance(result_item.get("household_recommendation"), dict)
        ):
            raise EnrichmentError(
                "Ticket 03 claim, judgment, validation, or advice layer is missing"
            )

        household = netdisk_state.get("household_notification")
        book = netdisk_state.get("book_kol_us")
        if (
            not _legal_household_terminal(household)
            or not isinstance(book, dict)
            or book.get("book") != "KOL-US"
            or book.get("paper_only") is not True
            or book.get("status") not in {"filled", "no_trade"}
            or not _SHA256.fullmatch(str(book.get("idempotency_key") or ""))
            or (
                book.get("status") == "no_trade"
                and not str(book.get("reason") or "").strip()
            )
        ):
            raise EnrichmentError("Ticket 03 dual-output receipts are incomplete")
        assert isinstance(household, dict)
        publication_report = None
        if (
            isinstance(result_item.get("daily_terminal"), dict)
            or household.get("status") == "suppressed"
        ):
            publication_report = _validate_daily_publication_terminal(
                result_item,
                household_status=str(household["status"]),
            )

        decision_events = _read_jsonl(self.decision_output / "events.jsonl")
        notification_key = str(household["idempotency_key"])
        book_key = str(book["idempotency_key"])
        notification_claims = [
            row
            for row in decision_events
            if row.get("event") == "notification_send_claimed"
            and row.get("idempotency_key") == notification_key
        ]
        notification_aliases = [
            row
            for row in decision_events
            if row.get("event")
            == "notification_transport_content_alias_validated"
            and row.get("idempotency_key") == notification_key
        ]
        notification_receipts = [
            row
            for row in decision_events
            if row.get("event") == "notification_delivered"
            and row.get("idempotency_key") == notification_key
        ]
        notification_is_delivered = household.get("status") == "delivered"
        notification_terminal_count = (
            len(notification_receipts) if notification_is_delivered else 1
        )
        paper_rows = [
            row
            for row in _read_jsonl(
                self.decision_output / "book_kol_us" / "decisions.jsonl"
            )
            if row.get("idempotency_key") == book_key
        ]
        capture_rows = [
            row
            for row in self.capture_store.events()
            if row.get("job_id") == capture_job_id
        ]
        side_effect_counts = {
            "capture": sum(
                row.get("event") == "capture_detected" for row in capture_rows
            ),
            "upload": sum(
                row.get("event") == "netdisk_upload_started"
                for row in netdisk_events
            ),
            "transcript_request": sum(
                row.get("event") == "netdisk_transcript_requested"
                for row in netdisk_events
            ),
            "ai_note_request": sum(
                row.get("event") == "netdisk_ai_note_triggered"
                for row in netdisk_events
            ),
            "household_notification": notification_terminal_count,
            "book_kol_us": len(paper_rows),
        }
        if (
            side_effect_counts
            != {
                "capture": 1,
                "upload": 1,
                "transcript_request": 1,
                "ai_note_request": 1,
                "household_notification": 1,
                "book_kol_us": 1,
            }
            or len(notification_claims) > 1
            or len(notification_aliases) > 1
            or (
                notification_is_delivered
                and not (notification_claims or notification_aliases)
            )
            or (
                not notification_is_delivered
                and bool(
                    notification_claims
                    or notification_aliases
                    or notification_receipts
                )
            )
            or sum(
                row.get("event") == "netdisk_decisions_completed"
                for row in netdisk_events
            )
            != 1
            or sum(
                row.get("event") == "cloud_handoff_published"
                and row.get("capture_job_id") == capture_job_id
                for row in self.events()
            )
            != 1
        ):
            raise EnrichmentError("Ticket 03 side effects are not exactly once")

        acceptance = {
            "schema_version": 1,
            "ticket": "03-xiaocao-live-to-decisions",
            "status": "completed",
            "completion_basis": "deterministic_receipts",
            "capture": {
                "capture_job_id": capture_job_id,
                "live_id": media["live_id"],
                "media_basename": media["media_basename"],
                "media_sha256": media["media_sha256"],
                "media_size_bytes": media["media_size_bytes"],
                "media_duration_seconds": media["media_duration_seconds"],
                "raw_source_retained": False,
            },
            "cleanup": {
                "observed_at": cleanup["observed_at"],
                "evidence_sha256": cleanup["cleanup_evidence_sha256"],
                "completed_before_first_netdisk_browser_action": True,
            },
            "handoff": {
                "handoff_sha256": handoff_event["handoff_sha256"],
                "netdisk_job_id": netdisk_job_id,
                "coordinator_large_payload_local_bytes": 0,
            },
            "enrichment": {
                "provider": netdisk_state.get("provider"),
                "transcript_sha256": transcript_sha,
                "transcript_character_count": transcript_characters,
                "audit_sha256": netdisk_state.get("audit_sha256"),
                "ai_note_template_no": 1,
                "ai_note_completion_required": False,
                "decision_bundle_sha256": netdisk_state.get(
                    "decision_bundle_sha256"
                ),
                "decision_result_sha256": netdisk_state.get(
                    "decision_result_sha256"
                ),
            },
            "decision_quality": {
                "decision_status": bundle_item["decision_status"],
                "knowledge_status": bundle_item["knowledge_status"],
                "market_first": True,
                "source_claims_separate_from_system_judgment": True,
                "current_market_validation_separate": True,
                "trade_information_coverage": bundle_item[
                    "trade_information_coverage"
                ],
            },
            "outputs": {
                "gray_report_status": (
                    "published" if publication_report else None
                ),
                "gray_report_url": (
                    publication_report.get("detail_url")
                    if publication_report
                    else None
                ),
                "gray_report_receipt": (
                    publication_report.get("receipt")
                    if publication_report
                    else None
                ),
                "household_status": household["status"],
                "household_reason": household.get("reason"),
                "household_advisory_only": True,
                "household_idempotency_key": notification_key,
                "book": "KOL-US",
                "book_paper_only": True,
                "book_status": book["status"],
                "book_no_trade_reason": (
                    str(book.get("reason") or "")
                    if book["status"] == "no_trade"
                    else None
                ),
                "book_idempotency_key": book_key,
            },
            "side_effect_counts": side_effect_counts,
            "rerun_external_side_effect_count": 0,
            "user_interaction": {
                "playback_prompt_count": 1,
                "steps": [
                    "open_target_enterprise_wechat_card",
                    "enter_password_if_required",
                    "play",
                ],
                "active_time_target_minutes": 5,
            },
            "created_at": self._clock().isoformat(timespec="seconds"),
        }
        acceptance_name = f"{capture_job_id}.json"
        if existing is not None:
            acceptance_name = (
                f"{capture_job_id}."
                f"{str(netdisk_state['decision_result_sha256'])[:16]}.json"
            )
        acceptance_path = self.output_dir / "acceptance" / acceptance_name
        _atomic_json(acceptance_path, acceptance)
        return self._append(
            "xiaocao_live_acceptance_ready",
            status="completed",
            completion_basis="deterministic_receipts",
            capture_job_id=capture_job_id,
            live_id=media["live_id"],
            media_sha256=media["media_sha256"],
            netdisk_job_id=netdisk_job_id,
            transcript_sha256=transcript_sha,
            decision_result_sha256=netdisk_state["decision_result_sha256"],
            acceptance_evidence_path=str(acceptance_path),
            acceptance_evidence_sha256=_sha256_file(acceptance_path),
            new_external_side_effect_count=0,
            idempotent_replay=False,
            next="none",
        )

    def reconcile_existing(
        self,
        capture_job_id: str,
        *,
        cleanup_evidence_path: Path | str,
        acceptance_evidence_path: Path | str,
    ) -> dict[str, Any]:
        """Bind historical real receipts without replaying an external action."""
        media = self.validate_media(capture_job_id)
        cleanup_path = Path(cleanup_evidence_path).expanduser().resolve()
        cleanup = _read_json(cleanup_path)
        validate_cleanup_evidence(cleanup)
        acceptance_path = Path(acceptance_evidence_path).expanduser().resolve()
        acceptance = _read_json(acceptance_path)
        capture = acceptance.get("capture")
        enrichment = acceptance.get("enrichment")
        outputs = acceptance.get("outputs")
        if not all(isinstance(value, dict) for value in (capture, enrichment, outputs)):
            raise EnrichmentError("Ticket 03 acceptance evidence is incomplete")
        if (
            capture.get("capture_job_id") != capture_job_id
            or capture.get("live_id") != media["live_id"]
            or capture.get("media_sha256") != media["media_sha256"]
            or capture.get("media_size_bytes") != media["media_size_bytes"]
            or capture.get("media_duration_seconds") != media["media_duration_seconds"]
        ):
            raise EnrichmentError("Ticket 03 capture acceptance binding failed")
        netdisk_job_id = str(enrichment.get("netdisk_job_id") or "")
        state = self.netdisk.status(netdisk_job_id)
        browser_events = [
            row
            for row in self.netdisk.store.read()
            if row.get("job_id") == netdisk_job_id
            and row.get("event")
            in {
                "netdisk_browser_liveness_ready",
                "netdisk_upload_claimed",
                "netdisk_video_ready",
            }
        ]
        if not browser_events:
            raise EnrichmentError("Ticket 03 browser-action chronology is missing")
        cleanup_at = _evidence_time(
            cleanup.get("observed_at"),
            field="cleanup.observed_at",
        )
        first_browser_at = min(
            _evidence_time(row.get("updated_at"), field="netdisk.updated_at")
            for row in browser_events
        )
        if cleanup_at > first_browser_at:
            raise EnrichmentError(
                "Ticket 03 Netdisk action began before capture cleanup completed"
            )
        if (
            state.get("status") != "decided"
            or state.get("video_sha256") != media["media_sha256"]
            or state.get("transcript_sha256") != enrichment.get("transcript_sha256")
            or state.get("audit_sha256") != enrichment.get("audit_sha256")
            or state.get("decision_result_sha256")
            != outputs.get("decision_result_sha256")
        ):
            raise EnrichmentError("Ticket 03 enrichment/output binding failed")
        transcript = Path(str(state.get("transcript_path") or "")).resolve()
        if (
            not transcript.is_file()
            or _sha256_file(transcript) != state.get("transcript_sha256")
        ):
            raise EnrichmentError("Ticket 03 complete transcript is missing or changed")
        validation_item = acceptance.get("decision_quality")
        if not isinstance(validation_item, dict):
            raise EnrichmentError("Ticket 03 decision-quality evidence is missing")
        validate_coverage_matrix(
            validation_item,
            evidence_text=transcript.read_text(encoding="utf-8"),
        )
        household = state.get("household_notification")
        book = state.get("book_kol_us")
        if (
            not _legal_household_terminal(household)
            or household.get("idempotency_key")
            != outputs.get("household_idempotency_key")
            or household.get("status")
            != outputs.get("household_status", "delivered")
            or not isinstance(book, dict)
            or book.get("book") != "KOL-US"
            or book.get("paper_only") is not True
            or book.get("idempotency_key") != outputs.get("book_idempotency_key")
            or (
                book.get("status") == "no_trade"
                and not str(book.get("reason") or "").strip()
            )
        ):
            raise EnrichmentError("Ticket 03 dual-output receipts are incomplete")
        if acceptance.get("side_effect_counts") != {
            "capture": 1,
            "upload": 1,
            "transcript_request": 1,
            "ai_note_request": 1,
            "household_notification": 1,
            "book_kol_us": 1,
        }:
            raise EnrichmentError("Ticket 03 side-effect counts are not exactly once")
        existing = self._event(
            "xiaocao_live_acceptance_reconciled",
            capture_job_id=capture_job_id,
        )
        if existing is not None:
            return {**existing, "idempotent_replay": True}
        handoff = {
            "schema_version": 1,
            "capture_job_id": capture_job_id,
            "live_id": media["live_id"],
            "media_basename": media["media_basename"],
            "media_sha256": media["media_sha256"],
            "netdisk_job_id": netdisk_job_id,
            "cloud_reference": (
                "baidu:/课程/自己的课/小草/" + media["media_basename"]
            ),
            "large_payload_local_bytes": 0,
            "reconciled_at": self._clock().isoformat(timespec="seconds"),
        }
        handoff_path = self.output_dir / "handoffs" / f"{capture_job_id}.json"
        _atomic_json(handoff_path, handoff)
        return self._append(
            "xiaocao_live_acceptance_reconciled",
            status="completed",
            completion_basis="deterministic_receipts",
            capture_job_id=capture_job_id,
            live_id=media["live_id"],
            media_sha256=media["media_sha256"],
            netdisk_job_id=netdisk_job_id,
            transcript_sha256=state["transcript_sha256"],
            decision_result_sha256=state["decision_result_sha256"],
            cleanup_evidence_sha256=_sha256_file(cleanup_path),
            acceptance_evidence_sha256=_sha256_file(acceptance_path),
            handoff_sha256=_sha256_file(handoff_path),
            coordinator_large_payload_local_bytes=0,
            new_external_side_effect_count=0,
            idempotent_replay=False,
            next="none",
        )

    def confirm(self, *, confirmation: str) -> dict[str, Any]:
        """Close a legacy acceptance that predates deterministic completion."""
        current = self.latest()
        if (
            current is None
            or current.get("status") not in {
                "awaiting_user_confirmation",
                "completed",
            }
        ):
            raise EnrichmentError(
                "Ticket 03 has no legacy acceptance awaiting confirmation"
            )
        if current.get("status") == "completed":
            return {**current, "idempotent_replay": True}
        if confirmation != "target_live_and_decision_value_confirmed":
            raise EnrichmentError("Ticket 03 confirmation value is invalid")
        return self._append(
            "xiaocao_live_completed",
            status="completed",
            capture_job_id=current["capture_job_id"],
            live_id=current["live_id"],
            media_sha256=current["media_sha256"],
            netdisk_job_id=current["netdisk_job_id"],
            transcript_sha256=current["transcript_sha256"],
            decision_result_sha256=current["decision_result_sha256"],
            user_confirmation=confirmation,
            new_external_side_effect_count=0,
            next="none",
        )
