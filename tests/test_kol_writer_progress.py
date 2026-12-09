from __future__ import annotations

from datetime import datetime
import hashlib

import pytest

from xiaocao.kol.writer_progress import (
    ConvergenceLedger,
    FailureFingerprint,
    ProgressContractError,
    RepairValidationLedger,
    RepairValidationReceipt,
    normalize_source_result,
    WriterProgress,
    _acceptance_fingerprint_report,
)


FAILURE_REVISION = "a" * 40
REPAIR_REVISION = "b" * 40


def _fingerprint() -> FailureFingerprint:
    return FailureFingerprint(
        adapter="lv_text_image",
        category="identity_error",
        code="blocked_download_frame_missing",
        stage="browser_download_recovery",
        failure_revision=FAILURE_REVISION,
        provider_contract_version="baidu_netdisk_download_v1",
    )


def _claim_summary() -> dict[str, int]:
    return {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }


def _repair_receipt(
    progress: WriterProgress,
    *,
    profile: str = "kol_lv_download_recovery",
    repair_revision: str = REPAIR_REVISION,
) -> RepairValidationReceipt:
    failure = progress.failure
    return RepairValidationReceipt.create(
        message_id="c" * 64,
        content_sha256="d" * 64,
        failure_fingerprint=progress.failure_fingerprint,
        failure_revision=failure["failure_revision"],
        failure_code=failure["code"],
        failure_stage=failure["stage"],
        repair_revision=repair_revision,
        target_branch="main",
        target_branch_revision=repair_revision,
        targeted_test_profile=profile,
        test_command_digest="e" * 64,
        test_result_sha256="f" * 64,
        validated_at="2026-08-08T08:40:00+08:00",
    )


def _progress_rows() -> dict[str, WriterProgress]:
    fingerprint = _fingerprint()
    return {
        "continue": WriterProgress.continue_(
            item_identity="item-1",
            completed_stage="discovery",
            next_stage="download",
            claim_receipt_summary={
                "claim_count": 0,
                "receipt_count": 0,
                "uncertain_effect_count": 0,
            },
        ),
        "structured_input": WriterProgress.structured_input(
            item_identity="item-1",
            stage="semantic_input",
            request_kind="daily_analysis_input_required",
            request_id="request-1",
            request_schema_version=1,
            immutable_bindings={"evidence_sha256": "c" * 64},
            response_field="bundle_path",
            claim_receipt_summary=_claim_summary(),
        ),
        "wait_until": WriterProgress.wait_until(
            item_identity="item-1",
            category="provider_wait",
            code="transcript_processing",
            stage="cloud_enrichment",
            deadline="2026-08-08T12:30:00+08:00",
            attempt_budget={"attempted": 1, "maximum": 3},
            claim_receipt_summary=_claim_summary(),
        ),
        "repair_required": WriterProgress.repair_required(
            item_identity="item-1",
            fingerprint=fingerprint,
            repair_revision=None,
            affected_set_digest="d" * 64,
            claim_receipt_summary=_claim_summary(),
            targeted_test_profile="kol_lv_download_recovery",
            narrow_resume_surface="lv_text_image:item-1",
            retryability="retryable",
        ),
        "reconcile_required": WriterProgress.reconcile_required(
            item_identity="item-1",
            stage="publication_reconciliation",
            effect_kind="gray_report",
            claim_identity="claim-1",
            readback_operation="get_gray_report",
            claim_receipt_summary=_claim_summary(),
        ),
        "user_action_required": WriterProgress.user_action_required(
            item_identity="item-1",
            stage="provider_authentication",
            action="complete provider login",
            blocker_identity="provider-login",
            dedup_key="provider-login-item-1",
            claim_receipt_summary=_claim_summary(),
        ),
        "terminal": WriterProgress.terminal(
            item_identity="item-1",
            stage="mailbox_ack",
            content_terminal="promoted",
            gray_report_terminal="published",
            reminder_terminal="delivered",
            book_terminal="no_trade",
            knowledge_terminal="reusable_knowledge",
            ack_status="acked",
            new_external_effect_count=2,
            claim_receipt_summary={
                "claim_count": 2,
                "receipt_count": 2,
                "uncertain_effect_count": 0,
            },
        ),
    }


def test_writer_progress_has_exactly_seven_statuses_and_one_next_action_each():
    rows = _progress_rows()

    assert set(rows) == {
        "continue",
        "structured_input",
        "wait_until",
        "repair_required",
        "reconcile_required",
        "user_action_required",
        "terminal",
    }
    assert {name: row.next_action for name, row in rows.items()} == {
        "continue": "continue_in_process",
        "structured_input": "await_structured_input",
        "wait_until": "resume_after_deadline",
        "repair_required": "validate_repair_then_narrow_resume",
        "reconcile_required": "perform_authoritative_readback",
        "user_action_required": "await_user_action",
        "terminal": "stop",
    }
    for row in rows.values():
        assert WriterProgress.from_dict(row.to_dict()) == row


def test_writer_progress_rejects_missing_required_field_and_illegal_transition():
    repair = _progress_rows()["repair_required"]
    invalid = repair.to_dict()
    invalid.pop("targeted_test_profile")

    with pytest.raises(ProgressContractError, match="targeted_test_profile"):
        WriterProgress.from_dict(invalid)

    terminal = _progress_rows()["terminal"]
    with pytest.raises(ProgressContractError, match="matching repair closure"):
        repair.validate_transition_to(terminal)

    repair.validate_transition_to(
        terminal,
        evidence={
            "event": "repair_closed",
            "failure_fingerprint": repair.failure_fingerprint,
            "repair_revision": REPAIR_REVISION,
        },
    )


def test_completed_source_progress_preserves_event_identity_and_knowledge():
    progress = normalize_source_result(
        "subscription_video",
        {
            "status": "completed",
            "events": [{
                "kind": "source_event",
                "event_id": "video-1",
                "content_value": {"status": "promoted"},
                "gray_report": {"status": "published"},
                "alert": {"status": "not_eligible"},
                "book_kol_us": {"status": "no_trade"},
                "knowledge_effect": {"status": "reusable_knowledge"},
            }],
        },
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )

    assert progress.item_identity == "video-1"
    assert progress.details["knowledge_terminal"] == "reusable_knowledge"


def test_failure_fingerprint_is_stable_and_contains_only_safe_contract_fields():
    first = _fingerprint()
    second = _fingerprint()

    assert first.digest == second.digest
    assert first.to_dict() == {
        "adapter": "lv_text_image",
        "category": "identity_error",
        "code": "blocked_download_frame_missing",
        "stage": "browser_download_recovery",
        "failure_revision": FAILURE_REVISION,
        "provider_contract_version": "baidu_netdisk_download_v1",
        "digest": first.digest,
    }
    serialized = str(first.to_dict())
    assert "https://" not in serialized
    assert "/Users/" not in serialized
    assert "课程" not in serialized

    unsafe = first.to_dict()
    unsafe["source_url"] = "https://provider.invalid/private"
    with pytest.raises(ProgressContractError, match="unsupported field"):
        FailureFingerprint.from_dict(unsafe)


def test_convergence_ledger_recovers_counts_owner_and_matching_closure(tmp_path):
    clock_values = iter(
        [
            datetime.fromisoformat("2026-08-08T07:30:00+08:00"),
            datetime.fromisoformat("2026-08-08T07:31:00+08:00"),
            datetime.fromisoformat("2026-08-08T08:30:00+08:00"),
            datetime.fromisoformat("2026-08-08T08:45:00+08:00"),
        ]
    )
    path = tmp_path / "convergence.jsonl"
    progress = _progress_rows()["repair_required"]
    ledger = ConvergenceLedger(path, now=lambda: next(clock_values))

    ledger.record(progress, slot="2026-08-08T07:00+08:00")
    ledger.record(progress, slot="2026-08-08T07:00+08:00")
    ledger.record(progress, slot="2026-08-08T08:00+08:00")

    recovered = ConvergenceLedger(path).current(progress.failure_fingerprint)
    assert recovered == {
        "failure_fingerprint": progress.failure_fingerprint,
        "first_seen": "2026-08-08T07:30:00+08:00",
        "last_seen": "2026-08-08T08:30:00+08:00",
        "same_sweep_count": 1,
        "consecutive_slots": 2,
        "current_owner": "agent",
        "repair_receipt": None,
        "closure": None,
        "closed": False,
    }

    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(progress))
    ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-08T08:00+08:00",
    )

    closed = ConvergenceLedger(path).current(progress.failure_fingerprint)
    assert closed["closed"] is True
    assert closed["current_owner"] is None
    assert closed["repair_receipt"]["repair_revision"] == REPAIR_REVISION
    assert closed["closure"] == "2026-08-08T08:45:00+08:00"


def test_open_progress_restores_the_authoritative_repair_contract(tmp_path):
    progress = _progress_rows()["repair_required"]
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-08T07:30:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-08T07:00+08:00")

    assert ConvergenceLedger(
        tmp_path / "convergence.jsonl"
    ).active_progress("lv_text_image") == progress


def test_newer_repair_lifecycle_supersedes_old_fingerprint_on_same_surface(
    tmp_path,
):
    clock_values = iter(
        [
            datetime.fromisoformat("2026-08-08T07:30:00+08:00"),
            datetime.fromisoformat("2026-08-08T07:31:00+08:00"),
            datetime.fromisoformat("2026-08-08T07:32:00+08:00"),
        ]
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: next(clock_values),
    )
    older = _progress_rows()["repair_required"]
    newer = WriterProgress.repair_required(
        item_identity=older.item_identity,
        fingerprint=FailureFingerprint(
            adapter="lv_text_image",
            category="provider_error",
            code="provider_download_filtered",
            stage="provider_download_link",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="baidu_netdisk_download_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_lv_download_recovery",
        narrow_resume_surface="lv_text_image:item-1",
        retryability="not_retryable",
    )
    ledger.record(older, slot="2026-08-08T07:00+08:00")
    ledger.record(newer, slot="2026-08-08T07:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(newer))
    ledger.close_repair(
        newer.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-08T07:00+08:00",
    )

    assert ledger.active_progress("lv_text_image") is None
    pending = ledger.pending_resume("lv_text_image")
    assert pending is not None
    assert pending[0] == newer


@pytest.mark.parametrize(
    ("outcome", "expected_status"),
    [
        ({"status": "no_update"}, "terminal"),
        (
            {
                "status": "waiting",
                "waiting_items": [{
                    "identity": "item-1",
                    "stage": "cloud_transcript",
                    "category": "provider_wait",
                    "code": "transcript_pending",
                    "next_poll_not_before": "2026-08-08T12:30:00+08:00",
                }],
            },
            "wait_until",
        ),
        (
            {
                "status": "waiting",
                "waiting_items": [{
                    "identity": "item-1",
                    "version_key": "version-1",
                    "stage": "waiting_semantic_input",
                    "evidence_sha256": "c" * 64,
                }],
            },
            "structured_input",
        ),
        (
            {
                "status": "waiting",
                "waiting_items": [{
                    "identity": "item-1",
                    "stage": "publication_reconciliation",
                    "failure": {
                        "category": "uncertain_state",
                        "code": "publication_receipt_uncertain",
                        "stage": "publication_reconciliation",
                    },
                    "effect_kind": "gray_report",
                    "claim_identity": "gray-report-claim-1",
                    "readback_operation": "read_gray_report_receipt",
                }],
            },
            "reconcile_required",
        ),
        (
            {
                "status": "waiting",
                "failure": {
                    "category": "schema_error",
                    "code": "bundle_schema_invalid",
                    "stage": "semantic_validation",
                },
            },
            "repair_required",
        ),
    ],
)
def test_legacy_source_results_project_through_unified_progress(
    outcome,
    expected_status,
):
    progress = normalize_source_result(
        "lv_text_image",
        outcome,
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )

    assert progress.status == expected_status
    assert WriterProgress.from_dict(progress.to_dict()) == progress


def test_projected_repair_resumes_only_the_exact_waiting_item():
    progress = normalize_source_result(
        "wechat_official_accounts",
        {
            "status": "waiting",
            "repair_required": True,
            "waiting_items": [{
                "identity": "article-1",
                "version_key": "version-1",
                "stage": "evidence_materialization",
                "failure": {
                    "category": "schema_error",
                    "code": "image_notes_invalid",
                    "stage": "evidence_materialization",
                },
            }],
        },
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )

    assert progress.details["narrow_resume_surface"] == (
        "wechat_official_accounts:article-1"
    )


def test_uncertain_effect_without_exact_claim_binding_is_agent_repair():
    progress = normalize_source_result(
        "subscription_video",
        {
            "status": "waiting",
            "waiting_items": [{
                "identity": "video-1",
                "version_key": "version-1",
                "stage": "cloud_transfer_reconciliation",
                "failure": {
                    "category": "uncertain_state",
                    "code": "transfer_receipt_uncertain",
                    "stage": "cloud_transfer_reconciliation",
                },
            }],
        },
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )

    assert progress.status == "repair_required"
    assert progress.failure["category"] == "control_plane_handler_error"
    assert progress.failure["code"] == (
        "uncertain_effect_lacks_readback_binding"
    )


def test_read_only_provider_reconciliation_wait_is_not_an_uncertain_effect():
    progress = normalize_source_result(
        "lv_text_image",
        {
            "status": "waiting",
            "claim_receipt_summary": {
                "claim_count": 1,
                "receipt_count": 0,
                "uncertain_effect_count": 0,
            },
            "waiting_items": [{
                "identity": "image-1",
                "version_key": "version-1",
                "stage": "provider_preview_reconciliation",
                "failure": {
                    "category": "provider_error",
                    "code": "provider_preview_not_ready",
                    "stage": "provider_preview_reconciliation",
                },
                "next_poll_not_before": "2026-08-08T12:30:00+08:00",
            }],
        },
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )

    assert progress.status == "wait_until"
    assert progress.ownership == "provider"
    assert progress.details["code"] == "provider_preview_not_ready"
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }


@pytest.mark.parametrize("extra_uncertainty", [False, True])
def test_bound_transfer_wait_preserves_uncertainty_precedence(extra_uncertainty):
    item = {
        "identity": "transfer-1",
        "stage": "cloud_transfer_confirmation",
        "category": "provider_wait",
        "code": "waiting_cloud_transfer_receipt",
        "next_poll_not_before": "2026-08-08T12:30:00+08:00",
        "trigger_attempt": 1,
        "trigger_attempt_maximum": 2,
        "effect_kind": "cloud_transfer",
        "claim_identity": "lv_transfer:version-1:claim-1",
        "readback_operation": "read_lv_transfer_claim_receipt",
    }
    items = [item]
    if extra_uncertainty:
        items.append({
            **item,
            "identity": "transfer-2",
            "category": "uncertain_state",
            "claim_identity": "lv_transfer:version-2:claim-2",
        })
    progress = normalize_source_result(
        "subscription_video",
        {
            "status": "waiting",
            "waiting_items": items,
            "claim_receipt_summary": {
                "claim_count": len(items),
                "receipt_count": 0,
                "uncertain_effect_count": len(items),
            },
        },
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )
    assert progress.status == ("reconcile_required" if extra_uncertainty else "wait_until")
    assert progress.details["claim_receipt_summary"]["uncertain_effect_count"] == len(items)


def test_post_claim_lv_browser_eval_projects_download_repair_profile():
    progress = normalize_source_result(
        "lv_text_image",
        {
            "status": "waiting",
            "claim_receipt_summary": {
                "claim_count": 1,
                "receipt_count": 0,
                "uncertain_effect_count": 0,
            },
            "waiting_items": [{
                "identity": "pdf-1",
                "version_key": "version-1",
                "stage": "browser_eval",
                "failure": {
                    "category": "transport_error",
                    "code": "detached_mid_command",
                    "stage": "browser_eval",
                },
            }],
        },
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )

    assert progress.status == "repair_required"
    assert progress.details["targeted_test_profile"] == (
        "kol_lv_download_recovery"
    )


@pytest.mark.parametrize("accepted_alias", [False, True])
@pytest.mark.parametrize("with_new_event", [False, True])
def test_alias_reuse_keeps_receipts_without_counting_new_effects(accepted_alias, with_new_event):
    from xiaocao.kol.daily import DailyCoordinator

    event = {
        "event_id": "event-1",
        "gray_report": {"status": "published"},
        "alert": {"status": "delivered"},
        "book_kol_us": {"status": "no_trade"},
        "reconciled_existing": accepted_alias,
        "source_event_alias": {"new_external_side_effect_count": 0},
    }
    events = [event]
    if with_new_event:
        events.append({**event, "event_id": "event-2", "reconciled_existing": False})
    expected = (0 if accepted_alias else 2) + (2 if with_new_event else 0)
    outcome = {"name": "subscription_video", "status": "completed", "events": events}
    progress = normalize_source_result(
        "subscription_video", outcome,
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )
    assert progress.details["new_external_effect_count"] == expected
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 2 * len(events), "receipt_count": 2 * len(events),
        "uncertain_effect_count": 0,
    }
    state = DailyCoordinator._source_states([outcome])[0]
    assert state.get("new_external_effect_count", 0) == expected


def test_source_wait_without_durable_deadline_becomes_repair_required():
    progress = normalize_source_result(
        "lv_text_image",
        {
            "status": "waiting",
            "waiting_items": [{
                "identity": "item-1",
                "stage": "source_run",
            }],
        },
        failure_revision=FAILURE_REVISION,
        provider_contract_version="xiaocao_writer_v1",
    )

    assert progress.status == "repair_required"
    assert progress.failure["category"] == "internal_state_error"
    assert progress.failure["code"] == "progress_deadline_missing"
    assert progress.ownership == "agent"


def test_repair_closure_must_match_required_test_profile(tmp_path):
    progress = _progress_rows()["repair_required"]
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-08T07:30:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-08T07:00+08:00")

    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(
        _repair_receipt(progress, profile="unrelated_profile")
    )
    with pytest.raises(ProgressContractError, match="test profile does not match"):
        ledger.close_repair(
            progress.failure_fingerprint,
            repair_receipt=receipt,
            validation_ledger=validation,
            slot="2026-08-08T07:00+08:00",
        )


@pytest.mark.parametrize("adapter", ["lv_text_image", "subscription_video"])
def test_repair_closure_accepts_shared_lv_listing_browser_eval_profile(
    tmp_path,
    adapter,
):
    progress = WriterProgress.repair_required(
        item_identity=f"{adapter}:source",
        fingerprint=FailureFingerprint(
            adapter=adapter,
            category="transport_error",
            code="detached_mid_command",
            stage="browser_eval",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="d" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile=f"kol_{adapter}_browser_eval",
        narrow_resume_surface=f"{adapter}:source",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-09T19:50:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-09T19:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(
        progress,
        profile="kol_shared_lv_listing_browser_eval",
    ))

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-09T19:00+08:00",
    )

    assert closure["event"] == "repair_closed"
    assert closure["repair_receipt"]["targeted_test_profile"] == (
        "kol_shared_lv_listing_browser_eval"
    )


@pytest.mark.parametrize("adapter", ["lv_text_image", "subscription_video"])
def test_repair_closure_accepts_shared_lv_listing_validation_profile(
    tmp_path,
    adapter,
):
    progress = WriterProgress.repair_required(
        item_identity=f"{adapter}:source",
        fingerprint=FailureFingerprint(
            adapter=adapter,
            category="incomplete_scan",
            code="share_metadata_missing",
            stage="listing_validation",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="d" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile=f"kol_{adapter}_listing_validation",
        narrow_resume_surface=f"{adapter}:source",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-10T11:50:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-10T11:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(
        progress,
        profile="kol_shared_lv_listing_validation",
    ))

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-10T11:00+08:00",
    )

    assert closure["event"] == "repair_closed"
    assert closure["repair_receipt"]["targeted_test_profile"] == (
        "kol_shared_lv_listing_validation"
    )


@pytest.mark.parametrize(
    "failure_code",
    ["opencli_command_failed", "opencli_cdp_timeout", "opencli_timeout"],
)
def test_repair_closure_accepts_subscription_video_browser_eval_profile(
    tmp_path,
    failure_code,
):
    progress = WriterProgress.repair_required(
        item_identity="subscription_video:source",
        fingerprint=FailureFingerprint(
            adapter="subscription_video",
            category="transport_error",
            code=failure_code,
            stage="browser_eval",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile="kol_subscription_video_browser_eval",
        narrow_resume_surface="subscription_video:source",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-09T22:50:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-09T22:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(
        progress,
        profile="kol_subscription_video_browser_eval",
    ))

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-09T22:00+08:00",
    )

    assert closure["event"] == "repair_closed"


def test_repair_closure_accepts_lv_text_image_browser_open_profile(tmp_path):
    progress = WriterProgress.repair_required(
        item_identity="lv_text_image:source",
        fingerprint=FailureFingerprint(
            adapter="lv_text_image",
            category="transport_error",
            code="opencli_command_failed",
            stage="browser_open",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile="kol_lv_text_image_browser_open",
        narrow_resume_surface="lv_text_image:source",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-09T22:50:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-09T22:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(
        progress,
        profile="kol_lv_text_image_browser_open",
    ))

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-09T22:00+08:00",
    )

    assert closure["event"] == "repair_closed"
    assert closure["repair_receipt"]["targeted_test_profile"] == (
        "kol_lv_text_image_browser_open"
    )


def test_repair_closure_accepts_subscription_video_browser_open_profile(
    tmp_path,
):
    progress = WriterProgress.repair_required(
        item_identity="subscription_video:source",
        fingerprint=FailureFingerprint(
            adapter="subscription_video",
            category="timeout",
            code="opencli_timeout",
            stage="browser_open",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile="kol_subscription_video_browser_open",
        narrow_resume_surface="subscription_video:source",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-16T17:50:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-16T17:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(
        _repair_receipt(
            progress,
            profile="kol_subscription_video_browser_open",
        )
    )

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-16T17:00+08:00",
    )

    assert closure["event"] == "repair_closed"


def test_repair_closure_accepts_subscription_video_observability_profile_alias(
    tmp_path,
):
    progress = WriterProgress.repair_required(
        item_identity="video-1",
        fingerprint=FailureFingerprint(
            adapter="subscription_video",
            category="provider_contract_error",
            code="lv_transfer_response_unobserved_legacy",
            stage="cloud_transfer_confirmation",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile=(
            "kol_subscription_video_cloud_transfer_confirmation"
        ),
        narrow_resume_surface="subscription_video:video-1",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-14T15:15:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-14T14:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(
        progress,
        profile="kol_subscription_video_source_run",
    ))

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-14T14:00+08:00",
    )

    assert closure["event"] == "repair_closed"
    assert closure["repair_receipt"]["targeted_test_profile"] == (
        "kol_subscription_video_source_run"
    )


@pytest.mark.parametrize(
    ("category", "code", "stage", "targeted_test_profile"),
    [
        (
            "source_error",
            "source_temporarily_unavailable",
            "source_run",
            "kol_xiaocao_wechat_live_source_run",
        ),
        (
            "internal_state_error",
            "progress_deadline_missing",
            "compressed_capture",
            "kol_xiaocao_wechat_live_compressed_capture",
        ),
        (
            "internal_state_error",
            "progress_deadline_missing",
            "cloud_handoff",
            "kol_xiaocao_wechat_live_cloud_handoff",
        ),
        *[("input_error", code, "native_playback_input",
           "kol_xiaocao_wechat_live_native_playback_input") for code in (
            "native_playback_input_timeout",
            "native_playback_state_unresolved",
            "native_course_password_unresolved",
            "native_course_password_input_incomplete",
            "native_bridge_policy_denied",
            "native_bridge_target_unverified",
            "native_window_input_unavailable",
            "native_playback_activation_unverified",
        )],
    ],
)
def test_repair_closure_accepts_xiaocao_wechat_source_profile(
    tmp_path,
    category,
    code,
    stage,
    targeted_test_profile,
):
    progress = WriterProgress.repair_required(
        item_identity="xiaocao_wechat_live:source",
        fingerprint=FailureFingerprint(
            adapter="xiaocao_wechat_live",
            category=category,
            code=code,
            stage=stage,
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile=targeted_test_profile,
        narrow_resume_surface="xiaocao_wechat_live:source",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-10T11:30:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-10T11:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(_repair_receipt(
        progress,
        profile="kol_xiaocao_wechat_live_source_run",
    ))

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-10T11:00+08:00",
    )

    assert closure["event"] == "repair_closed"
    assert closure["repair_receipt"]["targeted_test_profile"] == (
        "kol_xiaocao_wechat_live_source_run"
    )


def test_repair_closure_refreshes_pending_resume(tmp_path):
    progress = _progress_rows()["repair_required"]
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-10T08:45:00+08:00"),
    )
    ledger.record(progress, slot="2026-08-10T08:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    first = validation.append(_repair_receipt(progress))
    ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=first,
        validation_ledger=validation,
        slot="2026-08-10T08:00+08:00",
    )
    refreshed_revision = "c" * 40
    refreshed = validation.append(
        _repair_receipt(
            progress,
            repair_revision=refreshed_revision,
        )
    )

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=refreshed,
        validation_ledger=validation,
        slot="2026-08-10T08:00+08:00",
    )

    assert closure["event"] == "repair_closed"
    assert closure["repair_receipt"]["repair_revision"] == (
        refreshed_revision
    )
    assert ledger.pending_resume("lv_text_image")[1] == closure


def test_shared_fingerprint_closes_and_resumes_only_exact_source(tmp_path):
    fingerprint = _fingerprint()
    def progress(identity):
        return WriterProgress.repair_required(
            item_identity=identity, fingerprint=fingerprint, repair_revision=None,
            affected_set_digest="d" * 64, claim_receipt_summary=_claim_summary(),
            targeted_test_profile="kol_lv_download_recovery",
            narrow_resume_surface=f"lv_text_image:{identity}", retryability="retryable",
        )
    first, second = progress("item-1"), progress("item-2")
    ledger = ConvergenceLedger(tmp_path / "convergence.jsonl")
    validation = RepairValidationLedger(tmp_path / "validation.jsonl")
    slot = "2026-08-10T08:00+08:00"
    ledger.record(first, slot=slot)
    ledger.record(second, slot=slot)
    with pytest.raises(ProgressContractError, match="multiple original targets"):
        ledger.progress_for_fingerprint("lv_text_image", fingerprint.digest)
    assert ledger.progress_for_fingerprint("lv_text_image", fingerprint.digest, item_identity="item-1") == first
    subject = hashlib.sha256(b"kol-source-repair\nlv_text_image\nitem-1").hexdigest()
    base = _repair_receipt(first)
    receipt = validation.append(RepairValidationReceipt.create(
        message_id=subject, content_sha256="d" * 64,
        failure_fingerprint=base.failure_fingerprint, failure_revision=base.failure_revision,
        failure_code=base.failure_code, failure_stage=base.failure_stage,
        repair_revision=base.repair_revision, target_branch=base.target_branch,
        target_branch_revision=base.target_branch_revision,
        targeted_test_profile=base.targeted_test_profile,
        test_command_digest=base.test_command_digest, test_result_sha256=base.test_result_sha256,
        validated_at=base.validated_at,
    ))
    ledger.close_repair(fingerprint.digest, repair_receipt=receipt,
                        validation_ledger=validation, slot=slot, item_identity="item-1",
                        expected_progress=first)
    assert ledger.active_progress("lv_text_image") == second
    assert ledger.current(fingerprint.digest)["closed"] is False
    report = _acceptance_fingerprint_report(ledger.events(), start=None,
        recent_start_date=datetime.fromisoformat("2026-08-01").date(), baseline={})
    assert report["fingerprints"]["open"] == [fingerprint.digest]
    assert ledger.pending_resume("lv_text_image", item_identity="item-1")[0] == first
    assert ledger.pending_resume("lv_text_image", item_identity="item-2") is None
    with pytest.raises(ProgressContractError, match="changed original target"):
        ledger.record_resume(fingerprint.digest, prior=first,
            following=WriterProgress.continue_(item_identity="item-2", completed_stage="discovery",
                next_stage="download", claim_receipt_summary={"claim_count": 0, "receipt_count": 0, "uncertain_effect_count": 0}), slot=slot)
    ledger.record_resume(fingerprint.digest, prior=first, following=_progress_rows()["terminal"], slot=slot)
    assert ledger.active_progress("lv_text_image") == second
    assert ledger.pending_resume("lv_text_image", item_identity="item-1") is None


@pytest.mark.parametrize("same_fingerprint", [True, False])
def test_same_surface_distinct_items_fail_closed(tmp_path, same_fingerprint):
    first = _progress_rows()["repair_required"]
    fingerprint = _fingerprint() if same_fingerprint else FailureFingerprint(
        adapter="lv_text_image", category="timeout", code="other_failure", stage="browser_eval",
        failure_revision=FAILURE_REVISION, provider_contract_version="baidu_netdisk_download_v1")
    other = WriterProgress.repair_required(item_identity="other", fingerprint=fingerprint,
        repair_revision=None, affected_set_digest="d" * 64, claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_lv_download_recovery", narrow_resume_surface="lv_text_image:item-1",
        retryability="retryable")
    ledger = ConvergenceLedger(tmp_path / "convergence.jsonl")
    slot = "2026-08-10T08:00+08:00"
    ledger.record(first, slot=slot)
    ledger.record(other, slot=slot)
    with pytest.raises(ProgressContractError, match="surface has multiple original targets"):
        ledger.active_progress("lv_text_image")
    ledger._append({"event": "repair_closed", "slot": slot,
                    "failure_fingerprint": first.failure_fingerprint,
                    "repair_receipt": {"failure_fingerprint": first.failure_fingerprint}})
    assert ledger.current(first.failure_fingerprint)["closed"] is False
    report = _acceptance_fingerprint_report(ledger.events(), start=None,
        recent_start_date=datetime.fromisoformat("2026-08-01").date(), baseline={})
    assert first.failure_fingerprint in report["fingerprints"]["open"]


def test_legacy_surface_selector_ignores_newer_unrelated_closure(tmp_path):
    slot = "2026-08-10T08:00+08:00"
    ledger = ConvergenceLedger(tmp_path / "convergence.jsonl")
    validation = RepairValidationLedger(tmp_path / "validation.jsonl")
    first = WriterProgress.repair_required(item_identity="lv_text_image:source", fingerprint=_fingerprint(),
        repair_revision=None, affected_set_digest="d" * 64, claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_lv_download_recovery", narrow_resume_surface="lv_text_image:source", retryability="retryable")
    second_fingerprint = FailureFingerprint(adapter="lv_text_image", category="identity_error",
        code="different_failure", stage="browser_download_recovery", failure_revision=FAILURE_REVISION,
        provider_contract_version="baidu_netdisk_download_v1")
    second = WriterProgress.repair_required(item_identity="other", fingerprint=second_fingerprint,
        repair_revision=None, affected_set_digest="d" * 64, claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_lv_download_recovery", narrow_resume_surface="lv_text_image:other", retryability="retryable")
    for progress in (first, second):
        ledger.record(progress, slot=slot)
        receipt = validation.append(_repair_receipt(progress))
        ledger.close_repair(progress.failure_fingerprint, repair_receipt=receipt, validation_ledger=validation, slot=slot)
    assert ledger.pending_resume("lv_text_image")[0] == second
    selected = ledger.pending_resume("lv_text_image", narrow_resume_surface="lv_text_image:source",
                                     failure_fingerprint=first.failure_fingerprint)
    assert selected[0] == first


@pytest.mark.parametrize("terminal_status", ["expired", "historical_baseline", "superseded", "completed"])
@pytest.mark.parametrize("new_handoff", [False, True])
def test_exact_xiaocao_no_update_requires_completed_original(tmp_path, terminal_status, new_handoff):
    fingerprint = FailureFingerprint(adapter="xiaocao_wechat_live", category="provider_contract_error",
        code="original_catalog_binding_invalid", stage="recorded_catalog",
        failure_revision=FAILURE_REVISION, provider_contract_version="xiaocao_writer_v1")
    prior = WriterProgress.repair_required(item_identity="original", fingerprint=fingerprint,
        repair_revision=None, affected_set_digest="d" * 64, claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_xiaocao_wechat_live_recorded_catalog",
        narrow_resume_surface="xiaocao_wechat_live:original", retryability="retryable")
    ledger = ConvergenceLedger(tmp_path / "convergence.jsonl")
    validation = RepairValidationLedger(tmp_path / "validation.jsonl")
    slot = "2026-08-10T08:00+08:00"
    ledger.record(prior, slot=slot)
    receipt = validation.append(_repair_receipt(prior, profile="kol_xiaocao_wechat_live_source_run"))
    ledger.close_repair(fingerprint.digest, repair_receipt=receipt, validation_ledger=validation, slot=slot)
    following = normalize_source_result("xiaocao_wechat_live", {"status": "no_update"},
        failure_revision=FAILURE_REVISION, provider_contract_version="xiaocao_writer_v1")
    outcome = {"status": "no_update", "identity": "original", "already_completed": terminal_status != "expired",
               "terminal_status": terminal_status}
    if new_handoff:
        outcome.update(already_completed=False, handoff_dispatched=True,
                       handoff_id="b" * 64, mailbox_content_sha256="f" * 64)
    if terminal_status != "completed":
        with pytest.raises(ProgressContractError, match="changed original target"):
            ledger.record_resume(fingerprint.digest, prior=prior, following=following, slot=slot, outcome=outcome)
    else:
        assert ledger.record_resume(fingerprint.digest, prior=prior, following=following, slot=slot, outcome=outcome)["event"] == "repair_resumed"


@pytest.mark.parametrize("outcome,expected", [("created", 1), ("already_present", 0)])
def test_exact_xiaocao_handoff_effect_count_tracks_receipt(outcome, expected):
    progress = normalize_source_result("xiaocao_wechat_live", {
        "status": "no_update", "identity": "original", "terminal_status": "completed",
        "handoff_dispatched": True, "handoff_id": "b" * 64,
        "mailbox_content_sha256": "f" * 64, "mailbox_outcome": outcome,
    }, failure_revision=FAILURE_REVISION, provider_contract_version="xiaocao_writer_v1")
    assert progress.item_identity == "original"
    assert progress.details["new_external_effect_count"] == expected


@pytest.mark.parametrize("change", [{}, {"identity": "another"}, {"handoff_dispatched": True},
                                  {"claim_receipt_summary": {"claim_count": 1, "receipt_count": 0,
                                                             "uncertain_effect_count": 1}}])
def test_exact_recorded_repair_closes_only_verified_unbound_expiry(tmp_path, change):
    fingerprint = FailureFingerprint(adapter="xiaocao_wechat_live", category="provider_contract_error",
        code="recorded_session_title_unverified", stage="recorded_catalog",
        failure_revision=FAILURE_REVISION, provider_contract_version="xiaocao_writer_v1")
    prior = WriterProgress.repair_required(item_identity="original", fingerprint=fingerprint,
        repair_revision=None, affected_set_digest="d" * 64, claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_xiaocao_wechat_live_recorded_catalog",
        narrow_resume_surface="xiaocao_wechat_live:original", retryability="retryable")
    ledger = ConvergenceLedger(tmp_path / "convergence.jsonl")
    validation = RepairValidationLedger(tmp_path / "validation.jsonl")
    slot = "2026-08-10T08:00+08:00"
    ledger.record(prior, slot=slot)
    receipt = validation.append(_repair_receipt(prior, profile="kol_xiaocao_wechat_live_source_run"))
    ledger.close_repair(fingerprint.digest, repair_receipt=receipt, validation_ledger=validation, slot=slot)
    outcome = {"status": "no_update", "identity": "original", "terminal_status": "expired",
               "expired_unbound_verified": True, "expiration_reason": "no_media_after_72_hours",
               "already_completed": False,
               "claim_receipt_summary": {"claim_count": 0, "receipt_count": 0, "uncertain_effect_count": 0},
               **change}
    def resume():
        following = normalize_source_result("xiaocao_wechat_live", outcome,
            failure_revision=FAILURE_REVISION, provider_contract_version="xiaocao_writer_v1")
        return following, ledger.record_resume(fingerprint.digest, prior=prior, following=following,
                                               slot=slot, outcome=outcome)
    if change:
        with pytest.raises(ProgressContractError):
            resume()
    else:
        following, result = resume()
        assert following.item_identity == "original" and following.details["content_terminal"] == "expired"
        assert result["event"] == "repair_resumed"
        assert ledger.pending_resume("xiaocao_wechat_live") is None


def test_repair_closure_maps_post_claim_lv_browser_eval_to_download_recovery(
    tmp_path,
):
    progress = WriterProgress.repair_required(
        item_identity="pdf-1",
        fingerprint=FailureFingerprint(
            adapter="lv_text_image",
            category="transport_error",
            code="detached_mid_command",
            stage="browser_eval",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="d" * 64,
        claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_lv_text_image_browser_eval",
        narrow_resume_surface="lv_text_image:pdf-1",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(tmp_path / "convergence.jsonl")
    ledger.record(progress, slot="2026-08-10T08:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(
        _repair_receipt(progress, profile="kol_lv_download_recovery")
    )

    closure = ledger.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-10T08:00+08:00",
    )

    assert closure["repair_receipt"]["targeted_test_profile"] == (
        "kol_lv_download_recovery"
    )


def test_repair_resume_persists_following_repair(tmp_path):
    prior = WriterProgress.repair_required(
        item_identity="subscription_video:source",
        fingerprint=FailureFingerprint(
            adapter="subscription_video",
            category="timeout",
            code="opencli_timeout",
            stage="browser_eval",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary=_claim_summary(),
        targeted_test_profile="kol_subscription_video_browser_eval",
        narrow_resume_surface="subscription_video:source",
        retryability="retryable",
    )
    following = WriterProgress.repair_required(
        item_identity="subscription_video:source",
        fingerprint=FailureFingerprint(
            adapter="subscription_video",
            category="timeout",
            code="private_directory_load_timeout",
            stage="private_listing_validation",
            failure_revision=REPAIR_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="e" * 64,
        claim_receipt_summary=_claim_summary(),
        targeted_test_profile=(
            "kol_subscription_video_private_listing_validation"
        ),
        narrow_resume_surface="subscription_video:source",
        retryability="retryable",
    )
    ledger = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-10T08:45:00+08:00"),
    )
    ledger.record(prior, slot="2026-08-10T08:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(
        _repair_receipt(
            prior,
            profile="kol_subscription_video_browser_eval",
        )
    )
    ledger.close_repair(
        prior.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-10T08:00+08:00",
    )

    resume = ledger.record_resume(
        prior.failure_fingerprint,
        following=following,
        slot="2026-08-10T08:00+08:00",
    )

    assert resume["event"] == "repair_resumed"
    assert ledger.active_progress("subscription_video") == following
    assert ledger.pending_resume("subscription_video") is None


def test_repair_closure_rejects_unpersisted_receipt(tmp_path):
    progress = _progress_rows()["repair_required"]
    ledger = ConvergenceLedger(tmp_path / "convergence.jsonl")
    ledger.record(progress, slot="2026-08-08T07:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")

    with pytest.raises(ProgressContractError, match="validation ledger"):
        ledger.close_repair(
            progress.failure_fingerprint,
            repair_receipt=_repair_receipt(progress),
            validation_ledger=validation,
            slot="2026-08-08T07:00+08:00",
        )
