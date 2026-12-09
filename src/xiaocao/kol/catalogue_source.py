"""Identity and time evidence for independently observed course recordings.

This module does not open a player or create capture, download, or handoff
claims.  In particular an observed catalogue entry is not a WeChat message.
"""
from __future__ import annotations

from datetime import date, datetime
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterator, Mapping
from zoneinfo import ZoneInfo

from ._shared import append_integrity_jsonl, canonical_sha256, read_integrity_jsonl
from .replay_catalog import ReplayCatalogConfig, ReplayCatalogReader
from .human_playback import _course_title_key

class CatalogueSourceError(ValueError):
    pass


def catalogue_source(row: Mapping[str, Any], *, app_id: str, observed_at: str) -> dict[str, Any]:
    """Build a credential-free source identity from a real catalogue row."""
    if not isinstance(row, Mapping):
        raise CatalogueSourceError("catalogue entry identity is invalid")
    app = app_id
    course = row.get("course_id")
    resource = row.get("resource_id")
    title = row.get("title")
    duration = row.get("duration_seconds")
    resource_type = row.get("resource_type", 3)
    if (not all(isinstance(value, str) for value in (app, course, resource, title))
        or not re.fullmatch(r"app[A-Za-z0-9]+", app)
        or not re.fullmatch(r"course_[A-Za-z0-9]+", course)
        or not re.fullmatch(r"v_[0-9a-f]{24}", resource)
        or not title.strip() or type(resource_type) is not int or resource_type != 3
        or isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0):
        raise CatalogueSourceError("catalogue entry identity is invalid")
    try:
        observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        if observed.tzinfo is None:
            raise ValueError("timezone missing")
        observed = observed.astimezone(ZoneInfo("Asia/Shanghai"))
    except (ValueError, AttributeError):
        raise CatalogueSourceError("catalogue observation time is invalid") from None
    dates = re.findall(r"(?<!\d)(\d{1,2})月(\d{1,2})日", title)
    if len(dates) != 1:
        raise CatalogueSourceError("catalogue event date is ambiguous")
    month, day = map(int, dates[0])
    detail_file_name = row.get("detail_file_name")
    dated_title = title
    if detail_file_name is not None:
        if not isinstance(detail_file_name, str) or not (
            _course_title_key(detail_file_name) == _course_title_key(title)
            or re.fullmatch(
                re.escape(_course_title_key(title)) + r"[Yy][Jj]\(\d+\)-20\d{2}-\d{2}-\d{2}\d{2}:\d{2}:\d{2}",
                _course_title_key(detail_file_name),
            )
        ):
            raise CatalogueSourceError("catalogue detail title differs from list")
        dated_title = detail_file_name
    chinese_years = re.findall(r"(?<!\d)(20\d{2})\s*年\s*\d{1,2}月\d{1,2}日", dated_title)
    explicit = re.findall(r"(?<!\d)(20\d{2})([-/.])(\d{1,2})\2(\d{1,2})(?!\d)", dated_title)
    if len(chinese_years) > 1 or len(explicit) > 1:
        raise CatalogueSourceError("catalogue title dates conflict")
    if not chinese_years and not explicit:
        raise CatalogueSourceError("catalogue event year is not evidenced")
    try:
        event_day = (date(int(explicit[0][0]), int(explicit[0][2]), int(explicit[0][3])) if explicit
                     else date(int(chinese_years[0]), month, day))
    except ValueError:
        raise CatalogueSourceError("catalogue title date is invalid") from None
    if (event_day.month != month or event_day.day != day
        or event_day > observed.date()
        or (chinese_years and int(chinese_years[0]) != event_day.year)):
        raise CatalogueSourceError("catalogue title dates conflict")
    is_preopen = any(word in title for word in ("盘前", "早盘"))
    is_review = any(word in title for word in ("复盘", "晚盘"))
    if (is_preopen == is_review or '直播' not in title
        or not any(word in title for word in ('大师班', '复盘直播', '早盘直播', '盘前直播'))
        or re.search(r'(?:课程介绍|预告|直播预告|试播|剪辑|片段|第[0-9一二三四五]+[段部分])', title)):
        raise CatalogueSourceError("catalogue session wording is unverified")
    identity_input = {"app_id": app, "course_id": course, "resource_id": resource}
    identity_digest = hashlib.sha256(json.dumps(identity_input, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "source_kind": "recorded_course_catalogue",
        "identity": "kol-catalogue-" + identity_digest,
        **identity_input,
        "title": title,
        "duration_seconds": duration,
        "source_event_date": event_day.isoformat(),
        "source_event_date_precision": "day",
        "source_event_date_basis": "merchant_detail_file_name" if detail_file_name else "catalogue_title",
        **({"detail_file_name": detail_file_name} if detail_file_name else {}),
        "session_hint": "preopen" if is_preopen else "review",
        "session_verified": False,
        "observed_at": observed.isoformat(),
        "source_time_basis": "catalogue_observed_at",
    }


def reconcile_catalogue_observation(
    previous: Mapping[str, Any] | None,
    current: Mapping[str, Any],
) -> dict[str, Any]:
    """Retain the first observation; require review of changed resource metadata."""
    try:
        canonical = catalogue_source(current, app_id=current["app_id"], observed_at=current["observed_at"])
        if dict(current) != canonical:
            raise CatalogueSourceError("catalogue observation contains invalid provenance")
        if previous is not None:
            prior = dict(previous)
            prior.pop("first_qualified_at", None)
            if prior != catalogue_source(prior, app_id=prior["app_id"], observed_at=prior["observed_at"]):
                raise CatalogueSourceError("catalogue observation contains invalid provenance")
    except (KeyError, TypeError):
        raise CatalogueSourceError("catalogue observation contains invalid provenance") from None
    if previous is None:
        return {**dict(current), "first_qualified_at": current["observed_at"]}
    fields = ("source_kind", "identity", "app_id", "course_id", "resource_id",
              "title", "duration_seconds", "source_event_date", "source_event_date_precision",
              "source_event_date_basis", "detail_file_name", "session_hint", "session_verified")
    if any(previous.get(field) != current.get(field) for field in fields):
        raise CatalogueSourceError("catalogue resource metadata changed")
    first = previous.get("first_qualified_at")
    try:
        first_time = datetime.fromisoformat(str(first).replace("Z", "+00:00"))
        previous_time = datetime.fromisoformat(str(previous["observed_at"]).replace("Z", "+00:00"))
        now_time = datetime.fromisoformat(str(current["observed_at"]).replace("Z", "+00:00"))
        if (first_time.tzinfo is None or previous_time.tzinfo is None or now_time.tzinfo is None
            or first_time > previous_time or previous_time > now_time
            or first_time.astimezone(ZoneInfo("Asia/Shanghai")).date() < date.fromisoformat(current["source_event_date"])):
            raise ValueError("observation order")
    except (ValueError, KeyError):
        raise CatalogueSourceError("catalogue observation order is invalid") from None
    return {**dict(current), "first_qualified_at": first}


def completed_resource_matches(previous: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """Recognize a shortened label only for an already-receipted exact resource."""
    fields = ("identity", "app_id", "course_id", "resource_id", "duration_seconds",
              "source_event_date", "session_hint")
    if any(previous.get(field) != current.get(field) for field in fields):
        return False
    old_name = previous.get("detail_file_name") or previous.get("title")
    new_name = current.get("detail_file_name") or current.get("title")
    return (isinstance(old_name, str) and isinstance(new_name, str)
            and _course_title_key(old_name) == _course_title_key(new_name))


class CatalogueInventory:
    """Append-only inventory. No capture or external effect is created here."""

    def __init__(self, path: Path, config: ReplayCatalogConfig):
        self.path = Path(path).expanduser().resolve()
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self.config = config

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _rows(self) -> list[dict[str, Any]]:
        return read_integrity_jsonl(self.path, max_line_bytes=1048576,
                                    label="catalogue inventory", error_factory=CatalogueSourceError)

    def observe(self, *, reader: ReplayCatalogReader | None = None,
                now: Any = None, resolve_detail_for=None) -> dict[str, Any]:
        """Read one complete configured catalogue and persist its dated candidates."""
        reader = reader or ReplayCatalogReader(self.config)
        if reader.config != self.config:
            raise CatalogueSourceError("catalogue reader configuration changed")
        rows = reader.read()
        if not isinstance(rows, list) or len(rows) > 500:
            raise CatalogueSourceError("catalogue scan is incomplete")
        observed = (now or (lambda: datetime.now(ZoneInfo("Asia/Shanghai"))))()
        if not isinstance(observed, datetime) or observed.tzinfo is None:
            raise CatalogueSourceError("catalogue observation time is invalid")
        candidates: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, Mapping) or row.get("course_id") != self.config.course_id:
                raise CatalogueSourceError("catalogue course binding changed")
            if row.get("resource_type") == 4:
                if (not isinstance(row.get("resource_id"), str)
                    or not re.fullmatch(r"l_[0-9a-f]{24}", row["resource_id"])
                    or not isinstance(row.get("title"), str) or not row["title"].strip()):
                    raise CatalogueSourceError("catalogue live entry is invalid")
                unresolved.append({"resource_id": row["resource_id"],
                    "title": row.get("title"), "resource_type": 4, "reason": "live_entry"})
                continue
            try:
                inspected_row = dict(row)
                try:
                    source = catalogue_source(row, app_id=self.config.app_id, observed_at=observed.isoformat())
                except CatalogueSourceError as exc:
                    if (str(exc) != "catalogue event year is not evidenced"
                        or resolve_detail_for is None or not resolve_detail_for(row)):
                        raise
                    inspected_row["detail_file_name"] = reader.recording_file_name(row)
                    source = catalogue_source(
                        inspected_row,
                        app_id=self.config.app_id, observed_at=observed.isoformat(),
                    )
                candidates.append(source)
            except CatalogueSourceError as exc:
                reason = str(exc)
                if reason not in {"catalogue event year is not evidenced", "catalogue event date is ambiguous",
                                  "catalogue title dates conflict", "catalogue title date is invalid",
                                  "catalogue session wording is unverified", "catalogue detail title differs from list"}:
                    raise
                unresolved.append({"resource_id": str(row.get("resource_id") or ""), "title": row.get("title"),
                    "resource_type": row.get("resource_type", 3), "duration_seconds": row.get("duration_seconds"),
                    **({"evidence_gap": {
                        "basis": "same_resource_list_detail_lack_year",
                        "resource_id": row["resource_id"],
                        "titles_sha256": canonical_sha256({
                            "list_title": row["title"],
                            "detail_file_name": inspected_row["detail_file_name"],
                        }),
                    }} if reason == "catalogue event year is not evidenced"
                       and inspected_row.get("detail_file_name")
                       and _course_title_key(row["title"]) == _course_title_key(inspected_row["detail_file_name"]) else {}),
                    "reason": reason})
        if len({row.get("resource_id") for row in rows}) != len(rows):
            raise CatalogueSourceError("catalogue resource is duplicated")
        if len({candidate["identity"] for candidate in candidates}) != len(candidates):
            raise CatalogueSourceError("catalogue resource is duplicated")
        with self._locked():
            if self.path.is_file():
                with self.path.open("rb") as handle:
                    handle.seek(0, 2)
                    if handle.tell():
                        handle.seek(-1, 2)
                        if handle.read(1) != b"\n":
                            raise CatalogueSourceError("catalogue inventory has an incomplete final line")
            latest: dict[str, dict[str, Any]] = {}
            unresolved_history: dict[str, list[dict[str, Any]]] = {}
            history = self._rows()
            previous_scan_time = None
            for row in history:
                if (type(row.get("schema_version")) is not int or row["schema_version"] != 1
                    or row.get("event") != "catalogue_scan_completed" or not isinstance(row.get("sources"), list)):
                    raise CatalogueSourceError("catalogue inventory event is invalid")
                if row.get("app_id") != self.config.app_id or row.get("course_id") != self.config.course_id:
                    raise CatalogueSourceError("catalogue inventory configuration changed")
                try:
                    scan_time = datetime.fromisoformat(str(row["observed_at"]).replace("Z", "+00:00"))
                    if scan_time.tzinfo is None or (previous_scan_time is not None and scan_time < previous_scan_time):
                        raise ValueError("scan time")
                    previous_scan_time = scan_time
                except (KeyError, ValueError):
                    raise CatalogueSourceError("catalogue inventory scan order is invalid") from None
                for source in row["sources"]:
                    if not isinstance(source, dict):
                        raise CatalogueSourceError("catalogue inventory event is invalid")
                    identity = source.get("identity")
                    if (not isinstance(identity, str) or source.get("app_id") != self.config.app_id
                        or source.get("course_id") != self.config.course_id):
                        raise CatalogueSourceError("catalogue inventory identity is invalid")
                    merged = reconcile_catalogue_observation(latest.get(identity), {
                        key: value for key, value in source.items() if key != "first_qualified_at"
                    })
                    if source.get("first_qualified_at") != merged["first_qualified_at"]:
                        raise CatalogueSourceError("catalogue inventory first observation changed")
                    latest[identity] = merged
                seen = row.get("seen_identities")
                unresolved_rows = row.get("unresolved")
                if (not isinstance(seen, list)
                    or not all(isinstance(identity, str) and identity in latest for identity in seen)
                    or len(set(seen)) != len(seen)
                    or not isinstance(unresolved_rows, list)
                    or row.get("catalogue_count") != len(seen) + len(unresolved_rows)):
                    raise CatalogueSourceError("catalogue inventory scan is incomplete")
                digest_input = [{key: value for key, value in latest[identity].items()
                                 if key not in {"observed_at", "first_qualified_at"}} for identity in seen]
                if row.get("catalogue_sha256") != canonical_sha256({"sources": digest_input, "unresolved": unresolved_rows}):
                    raise CatalogueSourceError("catalogue inventory scan digest changed")
                for unresolved_row in unresolved_rows:
                    if not isinstance(unresolved_row, dict) or not isinstance(unresolved_row.get("resource_id"), str):
                        raise CatalogueSourceError("catalogue inventory unresolved entry is invalid")
                    unresolved_history.setdefault(unresolved_row["resource_id"], []).append(unresolved_row)
            staged = []
            for item in candidates:
                previous_unresolved = unresolved_history.get(item["resource_id"], [])
                if (previous_unresolved
                    and any(previous.get(key) != item.get(key) for previous in previous_unresolved
                            for key in ("title", "duration_seconds"))):
                    unresolved.append({"resource_id": item["resource_id"], "title": item["title"],
                        "resource_type": 3, "duration_seconds": item["duration_seconds"],
                        "reason": "catalogue resource previously unresolved and changed"})
                    continue
                try:
                    staged.append(reconcile_catalogue_observation(latest.get(item["identity"]), item))
                except CatalogueSourceError as exc:
                    if str(exc) != "catalogue resource metadata changed":
                        raise
                    unresolved.append({"resource_id": item["resource_id"], "title": item["title"],
                        "resource_type": 3, "duration_seconds": item["duration_seconds"],
                        "reason": str(exc)})
            if previous_scan_time is not None and observed < previous_scan_time:
                raise CatalogueSourceError("catalogue inventory scan order is invalid")
            digest_input = [{key: value for key, value in source.items()
                             if key not in {"observed_at", "first_qualified_at"}} for source in staged]
            digest = canonical_sha256({"sources": digest_input, "unresolved": unresolved})
            duplicate = bool(history and previous_scan_time == observed
                             and history[-1].get("catalogue_sha256") == digest)
            if not duplicate:
                if previous_scan_time == observed:
                    raise CatalogueSourceError("catalogue scan changed at the same observation time")
                append_integrity_jsonl(self.path, {"schema_version": 1, "event": "catalogue_scan_completed",
                    "observed_at": observed.isoformat(), "app_id": self.config.app_id,
                    "course_id": self.config.course_id, "catalogue_count": len(rows),
                    "catalogue_sha256": digest, "sources": [source for source in staged if source["identity"] not in latest],
                    "seen_identities": [source["identity"] for source in staged], "unresolved": unresolved},
                    max_line_bytes=1048576, label="catalogue inventory",
                    error_factory=CatalogueSourceError)
        return {"status": "scanned", "observed_at": observed.isoformat(), "candidates": staged,
                "verified_current_sources": candidates,
                "unresolved": unresolved, "capture_started": False,
                "entitlement_verified": False, "cross_source_reconciled": False,
                "capture_eligible": False}


def validate_catalogue_item(
    item: Mapping[str, Any], identity: str, *, config: ReplayCatalogConfig | None = None,
) -> dict[str, Any] | None:
    """Validate independent provenance at each transition that can claim media."""
    if "catalogue_source" not in item:
        return None
    from .enrichment_types import EnrichmentError

    source = item["catalogue_source"]
    try:
        if not isinstance(source, dict):
            raise CatalogueSourceError("catalogue source is not an object")
        canonical = catalogue_source(source, app_id=source["app_id"], observed_at=source["observed_at"])
        if (source != canonical or canonical["identity"] != identity or item.get("identity") != identity
            or "published_at" in item or "message_sha256" in item
            or (config is not None and (canonical["app_id"], canonical["course_id"])
                != (config.app_id, config.course_id))):
            raise CatalogueSourceError("catalogue source binding changed")
    except (CatalogueSourceError, KeyError, TypeError) as exc:
        raise EnrichmentError("recorded catalogue provenance is invalid") from exc
    return canonical


def latest_shared_captures(ledger: Path, *, require_existing: bool = False) -> list[dict[str, Any]]:
    """Read standalone capture claims as well as the subscription manifest."""
    if not ledger.exists():
        if require_existing:
            raise CatalogueSourceError('shared capture ledger is missing')
        return []
    latest: dict[str, dict[str, Any]] = {}
    with ledger.open() as handle:
        for line in handle:
            if not line.strip():
                continue
            if not line.endswith('\n'):
                raise CatalogueSourceError('shared capture ledger has an incomplete tail')
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise CatalogueSourceError('shared capture ledger is unreadable') from exc
            if not isinstance(row, dict) or not isinstance(row.get('job_id'), str):
                raise CatalogueSourceError('shared capture ledger entry is invalid')
            latest[row['job_id']] = row
    return list(latest.values())


def shared_capture_matches(
    capture: Mapping[str, Any], source: Mapping[str, Any], *,
    file_id: str | None = None, media_hash: str | None = None,
    match_same_session: bool = False,
) -> str | None:
    """Find exact or unresolved same-session effects in the standalone ledger."""
    if not any(capture.get(key) for key in (
        'candidate', 'download_idempotency_key', 'download_task_id', 'media_path',
        'native_media_lineage', 'native_unbound_media', 'recorded_replay_binding',
    )):
        return None
    expected = capture.get('expected_source') or {}
    if expected.get('source_app_id') not in (None, source['app_id']):
        return None
    recording = (capture.get('recorded_replay_binding') or {}).get('recording') or {}
    resource_id = recording.get('resource_id') or expected.get('source_resource_id')
    if resource_id == source['resource_id']:
        return 'same_resource_has_shared_capture'
    if file_id and file_id == capture.get('expected_media_file_id'):
        return 'same_file_has_shared_capture'
    lineage = capture.get('native_media_lineage') or capture.get('recorded_replay_binding') or {}
    if media_hash and media_hash == lineage.get('media_resource_sha256'):
        return 'same_media_has_shared_capture'
    if resource_id and resource_id.startswith('v_') and not match_same_session:
        return None
    candidate = capture.get('candidate') or {}
    candidate_day = capture.get('source_event_date')
    if not candidate_day:
        prefix = str(candidate.get('date_prefix') or (candidate.get('filename') or '').split(' ', 1)[0])
        if re.fullmatch(r"[0-9]{8}", prefix):
            try:
                candidate_day = datetime.strptime(prefix, "%Y%m%d").date().isoformat()
            except ValueError:
                pass
    if candidate_day == source['source_event_date']:
        title = candidate.get('title') or ''
        morning = any(x in title for x in ('早盘', '盘前'))
        review = any(x in title for x in ('晚盘', '复盘'))
        if morning == review or ('preopen' if morning else 'review') == source['session_hint']:
            return 'same_session_has_shared_capture'
    return None
