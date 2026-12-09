from __future__ import annotations

import pytest
from datetime import datetime
from types import SimpleNamespace

from xiaocao.kol.catalogue_source import CatalogueInventory, CatalogueSourceError, catalogue_source, reconcile_catalogue_observation
from xiaocao.kol.replay_catalog import ReplayCatalogConfig
from xiaocao.kol._shared import canonical_sha256
import json


ROW = {
    "course_id": "course_Example",
    "resource_id": "v_6b0c3875e4b0694c5c20bf28",
    "title": "11月29日复盘大师班直播YJ(47)-2026-11-29 21:45:04",
    "duration_seconds": 15162,
}


def test_catalogue_identity_preserves_actual_observation_and_event_day():
    first = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    later = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T09:00:00+08:00")
    assert first["identity"] == later["identity"]
    assert first["source_event_date"] == "2026-11-29"
    assert first["source_event_date_basis"] == "catalogue_title"
    assert first["session_hint"] == "review" and first["session_verified"] is False
    assert first["source_time_basis"] == "catalogue_observed_at"
    assert first["observed_at"] == "2026-11-30T08:00:00+08:00"
    assert "source_message_sha256" not in first


@pytest.mark.parametrize("change", [
    {"title": "11月29日和11月30日复盘"},
    {"title": "11月29日复盘-2026-11-28 21:45:04"},
    {"title": "2025年11月29日复盘-2026-11-29 21:45:04"},
    {"resource_id": "l_6b0c3875e4b0694c5c20bf28"},
    {"duration_seconds": 0},
    {"resource_type": 4},
    {"title": "11月29日课程介绍-2026-11-29"},
    {"title": ["11月29日复盘-2026-11-29"]},
])
def test_catalogue_source_rejects_ambiguous_identity_or_date(change):
    with pytest.raises(CatalogueSourceError):
        catalogue_source({**ROW, **change}, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")


def test_catalogue_source_requires_evidence_for_year():
    row = {**ROW, "title": "12月31日复盘"}
    with pytest.raises(CatalogueSourceError, match="year is not evidenced"):
        catalogue_source(row, app_id="app123", observed_at="2027-01-01T07:00:00+08:00")


@pytest.mark.parametrize("row", [None, []])
def test_catalogue_source_rejects_non_mapping(row):
    with pytest.raises(CatalogueSourceError):
        catalogue_source(row, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")


@pytest.mark.parametrize("title", ["2025年11月29日复盘直播", "2025/11/29 11月29日复盘直播"])
def test_explicit_old_year_is_not_silently_redated(title):
    source = catalogue_source({**ROW, "title": title}, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    assert source["source_event_date"] == "2025-11-29"


def test_observation_time_preserves_subsecond_boundary():
    source = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00.900+08:00")
    assert source["observed_at"] == "2026-11-30T08:00:00.900000+08:00"


def test_reobservation_preserves_first_time_and_rejects_changed_resource():
    first = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    previous = reconcile_catalogue_observation(None, first)
    later = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T09:00:00+08:00")
    assert reconcile_catalogue_observation(previous, later)["first_qualified_at"] == first["observed_at"]
    changed = {**later, "duration_seconds": 1}
    with pytest.raises(CatalogueSourceError, match="metadata changed"):
        reconcile_catalogue_observation(previous, changed)
    previous = reconcile_catalogue_observation(previous, later)
    stale = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:30:00+08:00")
    with pytest.raises(CatalogueSourceError, match="order is invalid"):
        reconcile_catalogue_observation(previous, stale)
    with pytest.raises(CatalogueSourceError, match="order is invalid"):
        reconcile_catalogue_observation({**previous, "first_qualified_at": "2025-01-01T08:00:00+08:00"}, later)


def test_reobservation_rejects_forged_wechat_provenance():
    source = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    forged = {**source, "source_time_basis": "original_wechat_message", "source_message_sha256": "a" * 64}
    with pytest.raises(CatalogueSourceError, match="invalid provenance"):
        reconcile_catalogue_observation(None, forged)


def test_inventory_preserves_first_observation_and_rejects_changed_metadata(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    inventory = CatalogueInventory(tmp_path / "inventory.jsonl", config)
    rows = [ROW, {**ROW, "resource_id": "v_" + "a" * 24, "title": "11月30日复盘"}]
    reader = SimpleNamespace(config=config, read=lambda: rows)
    first = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    first_bytes = (tmp_path / "inventory.jsonl").read_bytes()
    inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    assert (tmp_path / "inventory.jsonl").read_bytes() == first_bytes
    second = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"))
    assert first["capture_started"] is False
    assert first["entitlement_verified"] is False and first["cross_source_reconciled"] is False
    assert first["capture_eligible"] is False
    assert first["unresolved"][0]["reason"] == "catalogue event year is not evidenced"
    assert second["candidates"][0]["first_qualified_at"] == first["observed_at"]
    rows[0] = {**ROW, "duration_seconds": 1}
    conflict = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T10:00:00+08:00"))
    assert not conflict["candidates"]
    assert any(row["reason"] == "catalogue resource metadata changed" for row in conflict["unresolved"])


def test_changed_old_recording_does_not_hide_new_distinct_recording(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    inventory = CatalogueInventory(tmp_path / "inventory.jsonl", config)
    rows = [ROW]
    reader = SimpleNamespace(config=config, read=lambda: rows)
    inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    rows[:] = [{**ROW, "duration_seconds": 1}, {**ROW, "resource_id": "v_" + "a" * 24}]
    result = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"))
    assert [item["resource_id"] for item in result["candidates"]] == ["v_" + "a" * 24]
    assert result["unresolved"][0]["reason"] == "catalogue resource metadata changed"
    rows[:] = [ROW, {**ROW, "resource_id": "v_" + "a" * 24}]
    restored = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T10:00:00+08:00"))
    assert [item["resource_id"] for item in restored["candidates"]] == ["v_" + "a" * 24]
    assert restored["unresolved"][0]["reason"] == "catalogue resource previously unresolved and changed"


def test_ambiguous_catalogue_entry_does_not_hide_a_distinct_valid_recording(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    inventory = CatalogueInventory(tmp_path / "inventory.jsonl", config)
    rows = [ROW, {**ROW, "resource_id": "v_" + "a" * 24, "title": "课程使用说明"}]
    result = inventory.observe(reader=SimpleNamespace(config=config, read=lambda: rows),
        now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    assert result["candidates"][0]["resource_id"] == ROW["resource_id"]
    assert result["unresolved"] == [{"resource_id": "v_" + "a" * 24, "title": "课程使用说明",
        "resource_type": 3, "duration_seconds": 15162, "reason": "catalogue event date is ambiguous"}]


def test_empty_inventory_is_bound_to_configured_course(tmp_path):
    first = ReplayCatalogConfig("app123", "course_Example", "token123")
    second = ReplayCatalogConfig("app999", "course_Other", "token999")
    path = tmp_path / "inventory.jsonl"
    CatalogueInventory(path, first).observe(reader=SimpleNamespace(config=first, read=lambda: []),
        now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    with pytest.raises(CatalogueSourceError, match="configuration changed"):
        CatalogueInventory(path, second).observe(reader=SimpleNamespace(config=second, read=lambda: []),
            now=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"))


def test_incomplete_tail_blocks_new_inventory_write(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    path = tmp_path / "inventory.jsonl"
    inventory = CatalogueInventory(path, config)
    reader = SimpleNamespace(config=config, read=lambda: [ROW])
    inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    before = path.read_bytes()
    with pytest.raises(CatalogueSourceError, match="incomplete final line"):
        inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"))
    assert path.read_bytes() == before


def test_unknown_inventory_schema_is_rejected(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    path = tmp_path / "inventory.jsonl"
    inventory = CatalogueInventory(path, config)
    reader = SimpleNamespace(config=config, read=lambda: [])
    inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    row = json.loads(path.read_text()); row.pop("event_id"); row["schema_version"] = 999
    row["event_id"] = canonical_sha256(row)
    path.write_text(json.dumps(row) + "\n")
    with pytest.raises(CatalogueSourceError, match="event is invalid"):
        inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"))


def test_undated_then_changed_resource_stays_unresolved(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    inventory = CatalogueInventory(tmp_path / "inventory.jsonl", config)
    rows = [{**ROW, "title": "11月29日复盘"}]
    reader = SimpleNamespace(config=config, read=lambda: rows)
    early = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    assert not early["candidates"] and early["unresolved"]
    rows[0] = ROW
    later = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"))
    assert not later["candidates"]
    assert later["unresolved"][0]["reason"] == "catalogue resource previously unresolved and changed"


def test_all_prior_unresolved_observations_are_checked(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    inventory = CatalogueInventory(tmp_path / "inventory.jsonl", config)
    rows = [ROW]
    reader = SimpleNamespace(config=config, read=lambda: rows)
    inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-28T08:00:00+08:00"))
    rows[0] = {**ROW, "title": "11月28日复盘"}
    inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-28T09:00:00+08:00"))
    rows[0] = ROW
    result = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    assert not result["candidates"]
    assert result["unresolved"][0]["reason"] == "catalogue resource previously unresolved and changed"


def test_catalogue_scan_only_opens_exact_course_and_reuses_discovered_identity(tmp_path, monkeypatch):
    from xiaocao.kol import recorded_flow, replay_catalog
    from xiaocao.kol.enrichment_types import EnrichmentDiagnosticError
    from xiaocao.kol.xiaocao_wechat import XiaocaoWechatLiveSubscription

    root = tmp_path / "source" / "subscription"
    root.mkdir(parents=True)
    (tmp_path / "kol_capture_jobs.jsonl").touch()
    (root.parent / "native_share_bridge.json").write_text(json.dumps({"replay_catalog": {
        "app_id": "app123", "course_id": ROW["course_id"], "mini_program_token": "token",
        "acquisition_mode": "recorded_course", "catalogue_discovery_since": "2026-11-29",
    }}))
    requests = []
    signed_in = False
    def browser(request):
        requests.append(request)
        return {"status": "course_list_ready" if signed_in else "account_login_required",
                "action": request["action"], "subscription_id": request["subscription_id"]}
    sub = XiaocaoWechatLiveSubscription(
        root, history_reader=lambda: {}, browser_exchange=browser, capture_driver=object(),
        clock=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"),
    )
    calls = []
    def scan(_reader):
        calls.append("catalogue")
        return [ROW, {**ROW, "resource_id": "v_" + "1" * 24, "title": "11月28日复盘-2026-11-28"}]
    monkeypatch.setattr(replay_catalog.ReplayCatalogReader, "read", scan)
    manifest = sub._load()
    with pytest.raises(EnrichmentDiagnosticError, match="account login"):
        recorded_flow.scan_catalogue(sub, manifest, check_session=True)
    assert not calls and not manifest["items"]
    assert requests[0]["course_url"].endswith(f"/{ROW['course_id']}?app_id=app123&sub_course_list_mode=0")
    signed_in = True
    first = recorded_flow.scan_catalogue(sub, manifest, check_session=True)
    second = recorded_flow.scan_catalogue(sub, manifest, check_session=True)
    assert len(first["discovered_identities"]) == 1
    assert second["discovered_identities"] == []
    item = manifest["items"][first["discovered_identities"][0]]
    assert item["catalogue_source"]["resource_id"] == ROW["resource_id"]
    assert "published_at" not in item and "message_sha256" not in item


def test_catalogue_handoff_retains_event_day_without_fake_message():
    from xiaocao.kol.enrichment_types import EnrichmentError
    from xiaocao.kol.xiaocao_live import catalogue_handoff_source, source_publication_time

    source = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    capsule = {
        "source_catalogue": source, "source_subscription_id": source["identity"],
        "source_event_date": "2026-11-29", "source_event_date_precision": "day",
        "source_time_basis": "catalogue_observed_at", "recorded_resource_id": ROW["resource_id"],
        "published_at": "2026-11-30T10:00:00+08:00",
    }
    assert catalogue_handoff_source(capsule) == source
    with pytest.raises(EnrichmentError, match="no evidence of its publication time"):
        source_publication_time(capsule)
    with pytest.raises(EnrichmentError, match="catalogue provenance"):
        source_publication_time({**capsule, "source_event_date": "2026-11-30"})
    with pytest.raises(EnrichmentError, match="catalogue provenance"):
        source_publication_time({**capsule, "source_message_sha256": "a" * 64})


def test_shared_standalone_capture_holds_same_session_without_matching_resource():
    from xiaocao.kol.catalogue_source import shared_capture_matches

    source = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    old = {
        "job_id": "kol-standalone",
        "status": "downloaded",
        "expected_source": {"source_app_id": "app123", "source_resource_id": "l_reused"},
        "candidate": {"filename": "20261129 11月29日复盘直播.mp4", "title": "11月29日复盘直播"},
        "download_task_id": "existing-task",
    }
    assert shared_capture_matches(old, source) == "same_session_has_shared_capture"
    assert shared_capture_matches({**old, "candidate": {**old["candidate"], "title": "11月29日盘前直播"}}, source) is None
    assert shared_capture_matches({**old, "expected_media_file_id": "12345678"}, source,
        file_id="12345678") == "same_file_has_shared_capture"


@pytest.mark.parametrize("suffix", ["课程介绍", "片段1", "第2部分"])
def test_catalogue_inventory_does_not_admit_incomplete_nor_unrelated_lesson(suffix):
    with pytest.raises(CatalogueSourceError, match="session wording"):
        catalogue_source({**ROW, "title": f"11月29日复盘大师班直播{suffix}-2026-11-29"},
                         app_id="app123", observed_at="2026-11-30T08:00:00+08:00")


def test_retry_dispatch_without_receipt_blocks_a_different_catalogue_capture(tmp_path):
    from xiaocao.kol.recorded_flow import catalogue_queue_blockers

    root = tmp_path / "xiaocao" / "subscription"
    root.mkdir(parents=True)
    (tmp_path / "kol_capture_jobs.jsonl").write_text(json.dumps({
        "job_id": "old-retry-job", "status": "download_retry_claimed",
    }) + "\n")
    sub = SimpleNamespace(output_dir=root)
    assert catalogue_queue_blockers(sub, {"items": {}}, except_identity="new-item") == ["old-retry-job"]


def test_missing_shared_ledger_is_not_treated_as_empty(tmp_path):
    from xiaocao.kol.catalogue_source import latest_shared_captures

    with pytest.raises(CatalogueSourceError, match="ledger is missing"):
        latest_shared_captures(tmp_path / "missing.jsonl", require_existing=True)


def test_new_iso_only_title_is_reported_for_review_instead_of_no_update(tmp_path, monkeypatch):
    from xiaocao.kol import recorded_flow, replay_catalog
    from xiaocao.kol.xiaocao_wechat import XiaocaoWechatLiveSubscription

    root = tmp_path / "source" / "subscription"
    root.mkdir(parents=True)
    (tmp_path / "kol_capture_jobs.jsonl").touch()
    (root.parent / "native_share_bridge.json").write_text(json.dumps({"replay_catalog": {
        "app_id": "app123", "course_id": ROW["course_id"], "mini_program_token": "token",
        "acquisition_mode": "recorded_course", "catalogue_discovery_since": "2026-11-29",
    }}))
    row = {**ROW, "title": "2026-12-12 复盘大师班直播"}
    monkeypatch.setattr(replay_catalog.ReplayCatalogReader, "read", lambda _: [row])
    sub = XiaocaoWechatLiveSubscription(
        root, history_reader=lambda: {}, browser_exchange=lambda _: {}, capture_driver=object(),
        clock=lambda: datetime.fromisoformat("2026-12-15T09:00:00+08:00"),
    )
    result = recorded_flow.scan_catalogue(sub, sub._load(), check_session=False)
    assert result["unresolved"][0]["resource_id"] == row["resource_id"]
    assert result["unresolved"][0]["reason"] == "catalogue event date is ambiguous"



def test_multipart_overlap_checks_existing_different_recorded_resource():
    from xiaocao.kol.catalogue_source import shared_capture_matches

    source = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    old = {
        "job_id": "old", "status": "downloaded", "source_event_date": "2026-11-29",
        "expected_source": {"source_app_id": "app123", "source_resource_id": "v_" + "a" * 24},
        "candidate": {"title": "11月29日复盘大师班直播"},
        "download_task_id": "existing",
    }
    assert shared_capture_matches(old, source, match_same_session=True) == "same_session_has_shared_capture"


@pytest.mark.parametrize("marker", ["YJ", "yj", "Yj", "yJ"])
def test_short_catalogue_title_uses_bound_detail_year_and_preserves_both_titles(tmp_path, marker):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    inventory = CatalogueInventory(tmp_path / "inventory.jsonl", config)
    short = {**ROW, "title": "11月29日复盘大师班直播"}
    details = []
    def detail(row):
        details.append(row["resource_id"])
        return ROW["title"].replace("YJ", marker)

    reader = SimpleNamespace(config=config, read=lambda: [short], recording_file_name=detail)
    before = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T08:00:00+08:00"))
    assert not before["candidates"]
    after = inventory.observe(reader=reader, now=lambda: datetime.fromisoformat("2026-11-30T09:00:00+08:00"),
                              resolve_detail_for=lambda row: row["resource_id"] == ROW["resource_id"])
    [source] = after["candidates"]
    assert details == [ROW["resource_id"]]
    assert source["title"] == short["title"]
    assert source["detail_file_name"] == ROW["title"].replace("YJ", marker)
    assert source["source_event_date"] == "2026-11-29"
    assert source["source_event_date_basis"] == "merchant_detail_file_name"


def test_exact_short_list_and_detail_missing_year_records_reader_evidence(tmp_path):
    config = ReplayCatalogConfig("app123", "course_Example", "token123")
    short = {**ROW, "title": "11月29日复盘大师班直播"}
    reader = SimpleNamespace(config=config, read=lambda: [short],
                             recording_file_name=lambda row: short["title"])
    result = CatalogueInventory(tmp_path / "inventory.jsonl", config).observe(
        reader=reader, now=lambda: datetime.fromisoformat("2026-12-09T08:00:00+08:00"),
        resolve_detail_for=lambda row: True,
    )
    [gap] = result["unresolved"]
    assert gap["reason"] == "catalogue event year is not evidenced"
    assert gap["evidence_gap"]["resource_id"] == short["resource_id"]
    assert gap["evidence_gap"]["basis"] == "same_resource_list_detail_lack_year"
    assert len(gap["evidence_gap"]["titles_sha256"]) == 64
    assert not result["candidates"]


def test_equal_short_detail_reports_missing_year_instead_of_title_mismatch():
    with pytest.raises(CatalogueSourceError, match="event year is not evidenced"):
        catalogue_source({**ROW, "title": "12月2日复盘直播",
                          "detail_file_name": "12月2日复盘直播"},
                         app_id="app123", observed_at="2026-12-09T11:00:00+08:00")


@pytest.mark.parametrize("change", [{}, {"duration_seconds": 1}, {"resource_id": "v_" + "a" * 24},
                                  {"detail_file_name": ROW["title"].replace("复盘", "晚盘")}])
def test_completed_resource_label_match_preserves_exact_file_date_and_identity(change):
    from xiaocao.kol.catalogue_source import completed_resource_matches

    previous = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    current = catalogue_source({**ROW, "title": "11月29日复盘大师班直播",
                               "detail_file_name": ROW["title"]},
                              app_id="app123", observed_at="2026-12-09T11:00:00+08:00")
    assert completed_resource_matches(previous, {**current, **change}) == (not change)


@pytest.mark.parametrize("status", ["completed", "capture_armed"])
def test_shortened_completed_resource_is_not_queued_again_but_unfinished_change_stays_pending(
    tmp_path, monkeypatch, status,
):
    from xiaocao.kol import recorded_flow, replay_catalog
    from xiaocao.kol.xiaocao_wechat import XiaocaoWechatLiveSubscription

    root = tmp_path / "source" / "subscription"
    root.mkdir(parents=True)
    (tmp_path / "kol_capture_jobs.jsonl").touch()
    options = {"app_id": "app123", "course_id": ROW["course_id"], "mini_program_token": "token",
               "acquisition_mode": "recorded_course", "catalogue_discovery_since": "2026-11-29"}
    (root.parent / "native_share_bridge.json").write_text(json.dumps({"replay_catalog": options}))
    config = ReplayCatalogConfig.from_dict(options)
    source = catalogue_source(ROW, app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
    CatalogueInventory(root / "catalogue_inventory.jsonl", config).observe(
        reader=SimpleNamespace(config=config, read=lambda: [ROW]),
        now=lambda: datetime.fromisoformat(source["observed_at"]),
    )
    sub = XiaocaoWechatLiveSubscription(
        root, history_reader=lambda: {}, capture_driver=object(),
        browser_exchange=lambda req: {**{k: req[k] for k in ("action", "subscription_id")},
                                      "status": "course_list_ready"},
        clock=lambda: datetime.fromisoformat("2026-12-09T11:00:00+08:00"),
    )
    manifest = sub._load()
    manifest["items"][source["identity"]] = {
        "identity": source["identity"], "catalogue_source": source, "status": status,
        "handoff_id": "a" * 64, "mailbox_content_sha256": "b" * 64,
    }
    monkeypatch.setattr(replay_catalog.ReplayCatalogReader, "read",
                        lambda _: [{**ROW, "title": "11月29日复盘大师班直播"}])
    monkeypatch.setattr(replay_catalog.ReplayCatalogReader, "recording_file_name", lambda *_: ROW["title"])
    result = recorded_flow.scan_catalogue(sub, manifest, check_session=True)
    assert not result["discovered_identities"] and not result["available_identities"]
    assert bool(result["unresolved"]) == (status != "completed")
    assert manifest["items"][source["identity"]]["catalogue_source"] == source


@pytest.mark.parametrize("detail", [
    "11月29日盘前大师班直播YJ(47)-2026-11-29 21:45:04",
    "11月29日复盘大师班直播YJ(47)-2026-11-28 21:45:04",
])
def test_short_catalogue_title_rejects_differently_dated_or_worded_detail(detail):
    with pytest.raises(CatalogueSourceError):
        catalogue_source({**ROW, "title": "11月29日复盘大师班直播", "detail_file_name": detail},
                         app_id="app123", observed_at="2026-11-30T08:00:00+08:00")
