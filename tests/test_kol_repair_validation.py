from __future__ import annotations

from datetime import datetime
from subprocess import CompletedProcess

import pytest

from xiaocao.kol.writer_progress import (
    ConvergenceLedger,
    FailureFingerprint,
    ProgressContractError,
    RepairValidationLedger,
    RepairValidationReceipt,
    RepairValidationService,
    WriterProgress,
    mailbox_projection_status,
)


FAILURE_REVISION = "a" * 40
REPAIR_REVISION = "b" * 40


def _context() -> dict[str, str]:
    return {
        "message_id": "c" * 64,
        "content_sha256": "d" * 64,
        "failure_fingerprint": "e" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "contract_error",
        "code": "mailbox_capsule_route_unsupported",
        "stage": "mailbox_routing",
        "targeted_test_profile": "kol_mailbox_exact_resume",
    }


def _household_context() -> dict:
    return {
        **_context(),
        "adapter": "lv_text_image",
        "category": "provider_error",
        "code": "lianghui_mcp_request_failed",
        "stage": "household_context",
        "targeted_test_profile": "kol_lv_text_image_household_context",
        "claim_receipt_summary": {
            "claim_count": 0, "receipt_count": 0, "uncertain_effect_count": 0,
        },
        "provider_recovery_target": {"source_identity": "f" * 64, "bundle_sha256": "0" * 64},
    }


def _provider_recovery_git(command: tuple[str, ...]) -> CompletedProcess[str]:
    if command == ("branch", "--show-current"):
        return CompletedProcess(command, 0, "main\n", "")
    if command[0] == "rev-parse":
        return CompletedProcess(command, 0, REPAIR_REVISION + "\n", "")
    if command[:2] == ("merge-base", "--is-ancestor"):
        return CompletedProcess(command, 0, "", "")
    # A transport recovery does not invent a repository change.
    if command[0] in {"diff-tree", "show"}:
        return CompletedProcess(command, 0, "unrelated.txt\n", "")
    raise AssertionError(command)


def test_household_context_provider_recovery_uses_live_proof_without_fake_commit(tmp_path):
    calls = []
    ledger = RepairValidationLedger(tmp_path / "repair.jsonl")

    def probe():
        calls.append("read_only_probe")
        return {"family_id": "private-family", "positions": [], "decision_view": {},
                "as_of": "2026-10-08T01:30:00Z"}

    service = RepairValidationService(
        tmp_path, ledger=ledger, git_runner=_provider_recovery_git,
        test_runner=lambda command: CompletedProcess(command, 0, "3 passed", ""),
        provider_recovery_probe=probe, now=lambda: "2026-10-08T01:30:01Z",
    )
    receipt = service.validate(_household_context())
    assert calls == ["read_only_probe"]
    assert receipt.provider_recovery["observed_at"] == "2026-10-08T01:30:00Z"
    assert "private-family" not in str(receipt.to_dict())
    assert ledger.receipts() == [receipt]
    assert service.require_current(_household_context(), repair_revision=REPAIR_REVISION) == receipt
    changed = _household_context()
    changed["provider_recovery_target"]["bundle_sha256"] = "1" * 64
    with pytest.raises(ProgressContractError, match="target changed"):
        service.require_current(changed, repair_revision=REPAIR_REVISION)
    tampered = receipt.to_dict()
    tampered["provider_recovery"]["readback_sha256"] = "2" * 64
    with pytest.raises(ProgressContractError, match="hash changed"):
        RepairValidationReceipt.from_dict(tampered)


@pytest.mark.parametrize("failure", [
    "effects", "missing_summary", "failed_probe", "malformed_probe",
    "stale_probe", "future_probe", "failed_tests", "wrong_profile",
    "missing_probe", "missing_target", "unpushed", "outside_lineage",
])
def test_household_context_provider_recovery_rejects_unproven_recovery(tmp_path, failure):
    context = _household_context()
    if failure == "effects":
        context["claim_receipt_summary"]["claim_count"] = 1
    if failure == "missing_summary":
        context.pop("claim_receipt_summary")
    if failure == "missing_target":
        context.pop("provider_recovery_target")
    if failure == "wrong_profile":
        context = _context()

    def probe():
        if failure == "failed_probe":
            raise RuntimeError("provider unavailable")
        if failure == "malformed_probe":
            return {"positions": []}
        return {"family_id": "private", "positions": [], "decision_view": {},
                "as_of": {
                    "stale_probe": "2026-10-08T01:20:00Z",
                    "future_probe": "2026-10-08T01:40:00Z",
                }.get(failure, "2026-10-08T01:30:00Z")}

    def git(command):
        if failure == "unpushed" and command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, FAILURE_REVISION, "")
        if failure == "outside_lineage" and command[0] == "merge-base":
            return CompletedProcess(command, 1, "", "")
        return _provider_recovery_git(command)

    ledger = RepairValidationLedger(tmp_path / "repair.jsonl")
    service = RepairValidationService(
        tmp_path, ledger=ledger, git_runner=git,
        test_runner=lambda command: CompletedProcess(command, 1 if failure == "failed_tests" else 0, "tests", ""),
        provider_recovery_probe=None if failure == "missing_probe" else probe,
        now=lambda: "2026-10-08T01:30:01Z",
    )
    with pytest.raises((ProgressContractError, RuntimeError)):
        service.validate(context)
    assert ledger.receipts() == []


@pytest.mark.parametrize(
    ("implementation_path", "regression_path"),
    [
        ("src/xiaocao/kol/mailbox.py", "tests/test_kol_mailbox.py"),
        ("src/xiaocao/kol/daily.py", "tests/test_kol_daily.py"),
        ("src/xiaocao/kol/publication.py", "tests/test_kol_publication.py"),
        (
            "src/xiaocao/kol/semantic_bundle.py",
            "tests/test_kol_semantic_bundle.py",
        ),
        ("scripts/kol_daily.py", "tests/test_kol_daily.py"),
        (
            "src/xiaocao/kol/semantic_delegation.py",
            "tests/test_kol_semantic_delegation.py",
        ),
        (
            "scripts/kol_daily.py",
            "tests/test_kol_daily_semantic_delegation.py",
        ),
        (
            "src/xiaocao/kol/netdisk_enrichment.py",
            "tests/test_kol_netdisk_enrichment.py",
        ),
        ("src/xiaocao/kol/household.py", "tests/test_kol_household.py"),
        (
            "src/xiaocao/kol/wechat_official.py",
            "tests/test_kol_wechat_official.py",
        ),
    ],
)
@pytest.mark.parametrize("semantic_input_wait", [False, True])
def test_repair_validation_runs_repo_owned_profile_and_persists_matching_receipt(
    tmp_path,
    implementation_path: str,
    regression_path: str,
    semantic_input_wait: bool,
) -> None:
    context = _context()
    if semantic_input_wait:
        context.update(
            category="processor_error",
            code="processor_result_incomplete",
            stage="waiting_semantic_input",
        )
        context.pop("targeted_test_profile")
    git_calls: list[tuple[str, ...]] = []

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        git_calls.append(command)
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == (
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            REPAIR_REVISION,
        ):
            return CompletedProcess(
                command,
                0,
                f"{implementation_path}\n{regression_path}\n",
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                f"Repair exact mailbox resume\n\nRepair-Fingerprint: {'e' * 64}\n",
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    def tests(command: tuple[str, ...]) -> CompletedProcess[str]:
        assert command == (
            "env",
            "PYTHONPATH=src",
            ".venv/bin/python",
            "-m",
            "pytest",
            "tests/test_kol_mailbox.py",
            "tests/test_kol_semantic_bundle.py",
            "tests/test_kol_daily.py",
            "tests/test_kol_wechat_official.py",
            "tests/test_kol_repair_validation.py",
            "tests/test_kol_semantic_delegation.py",
            "tests/test_kol_daily_semantic_delegation.py",
            "tests/test_kol_netdisk_enrichment.py",
            "tests/test_kol_household.py",
            "tests/test_kol_publication.py",
            "-q",
        )
        return CompletedProcess(command, 0, "42 passed\n", "")

    ledger = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    service = RepairValidationService(
        tmp_path,
        ledger=ledger,
        git_runner=git,
        test_runner=tests,
        now=lambda: "2026-08-08T09:00:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.message_id == "c" * 64
    assert receipt.failure_revision == FAILURE_REVISION
    assert receipt.repair_revision == REPAIR_REVISION
    assert receipt.target_branch == "main"
    assert receipt.test_status == "passed"
    assert receipt.test_result_sha256
    assert ledger.find_matching(context, repair_revision=REPAIR_REVISION) == receipt
    assert ("branch", "--show-current") in git_calls
    assert ("merge-base", "--is-ancestor", FAILURE_REVISION, REPAIR_REVISION) in git_calls


@pytest.mark.parametrize("changed", [
    {"adapter": "subscription_video"},
    {"category": "uncertain_state"},
    {"code": "unknown_input_error"},
    {"stage": "waiting_unknown_input"},
])
def test_semantic_input_repair_profile_rejects_other_failures(tmp_path, changed):
    context = {
        **_context(),
        "category": "processor_error",
        "code": "processor_result_incomplete",
        "stage": "waiting_semantic_input",
        **changed,
    }
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    with pytest.raises(ProgressContractError, match="no repository-owned"):
        service._expected_profile(context)


def test_repair_validation_maps_wechat_source_failure_to_exact_mailbox_profile(
    tmp_path,
) -> None:
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        **_context(),
        "category": "source_error",
        "code": "wechat_official_opencli_unsuccessful",
        "stage": "wechat_official_opencli",
    }
    context.pop("targeted_test_profile")

    assert service._expected_profile(context) == "kol_mailbox_exact_resume"


def test_repair_validation_closes_legacy_comment_auth_projection(tmp_path) -> None:
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        **_context(),
        "category": "user_action",
        "code": "wechat_official_comment_authentication_required",
        "stage": "wechat_official_validation",
    }
    context.pop("targeted_test_profile")

    assert service._expected_profile(context) == "kol_mailbox_exact_resume"


@pytest.mark.parametrize(
    ("category", "code", "stage"),
    [
        ("transport_error", "opencli_command_failed", "browser_command"),
        ("timeout", "opencli_timeout", "browser_eval"),
    ],
)
def test_repair_validation_maps_mailbox_wrapped_browser_failure_to_exact_profile(
    tmp_path,
    category: str,
    code: str,
    stage: str,
) -> None:
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        **_context(),
        "category": category,
        "code": code,
        "stage": stage,
    }

    assert service._expected_profile(context) == "kol_mailbox_exact_resume"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("repair_required", "repair_required"),
        ("reconcile_required", "repair_required"),
        ("user_action_required", "blocked"),
        ("terminal", "completed"),
        ("wait_until", "waiting"),
        (None, "waiting"),
    ],
)
def test_mailbox_projection_keeps_nonterminal_progress_visible(
    status: str | None,
    expected: str,
) -> None:
    progress = None if status is None else {"status": status}
    assert mailbox_projection_status(progress) == expected


@pytest.mark.parametrize(
    ("category", "code", "stage", "declared_profile"),
    [
        (
            "provider_error",
            "provider_download_filtered",
            "provider_download_link",
            "kol_lv_download_recovery",
        ),
        (
            "provider_error",
            "provider_download_link_errno_2",
            "provider_download_link",
            "kol_lv_text_image_provider_download_link",
        ),
        (
            "provider_error",
            "provider_frontend_target_not_ready",
            "provider_download_link",
            "kol_lv_text_image_provider_download_link",
        ),
        (
            "transport_error",
            "opencli_command_failed",
            "browser_download_recovery",
            "kol_lv_text_image_browser_download_recovery",
        ),
        (
            "control_plane_handler_error",
            "uncertain_effect_lacks_readback_binding",
            "provider_preview_reconciliation",
            "kol_lv_text_image_provider_preview_reconciliation",
        ),
        (
            "provider_error",
            "owner_download_control_ambiguous",
            "owner_cloud_download",
            "kol_lv_text_image_owner_cloud_download",
        ),
        (
            "identity_error",
            "owner_selection_mismatch",
            "owner_cloud_download",
            "kol_lv_text_image_owner_cloud_download",
        ),
        (
            "provider_error",
            "owner_stream_failed",
            "owner_cloud_download",
            "kol_lv_text_image_owner_cloud_download",
        ),
        (
            "provider_error",
            "owner_download_http_invalid",
            "owner_cloud_download",
            "kol_lv_text_image_owner_cloud_download",
        ),
        (
            "provider_error",
            "owner_cloud_transfer_errno_2",
            "owner_cloud_transfer",
            "kol_lv_text_image_owner_cloud_transfer",
        ),
    ],
)
def test_repair_validation_accepts_exact_lv_download_recovery_profile(
    tmp_path,
    category,
    code,
    stage,
    declared_profile,
) -> None:
    context = {
        "adapter": "lv_text_image",
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": category,
        "code": code,
        "stage": stage,
        "targeted_test_profile": declared_profile,
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/lv_subscription.py\n"
                    "tests/test_kol_lv_subscription.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                f"Repair Lv download\n\nRepair-Fingerprint: {'3' * 64}\n",
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_lv_subscription.py",
        "tests/test_kol_daily.py",
        "tests/test_kol_writer_progress.py",
        "tests/test_kol_repair_validation.py",
        "-q",
        "-k",
        (
            "reviewed_historical_small_items_retire or "
            "filtered_image_repair_records_identity_bound_preview_derivative or "
            "filtered_image_repair_uses_read_only_preview_surface or "
            "existing_image_claim_uses_read_only_preview_after_zero_download_readback or "
            "new_filtered_image_claim_uses_preview_without_frontend_trigger or "
            "read_only_provider_reconciliation_wait_is_not_an_uncertain_effect or "
            "download_confirmation_recovers_detached_eval_before_trigger or "
            "download_confirmation_recovers_detached_route_readback_within_bound or "
            "listing_recovers_two_detached_read_only_evals_within_bound or "
            "route_rebind_wakes_edge_target_before_opencli_recovery or "
            "provider_direct_link_recovers_detached_read_only_eval or "
            "provider_direct_link_does_not_retry_detached_command or "
            "detached_provider_link_uses_idempotent_owner_cloud_fallback or "
            "detached_frontend_link_uses_owner_cloud_without_retriggering_ui or "
            "browser_eval_diagnostic_preserves_safe_script_operation or "
            "owner_cloud_provider_errno_is_preserved_in_diagnostic or "
            "exact_listing_proves_parent_route_before_first_listing_eval or "
            "route_rebind_reawakens_edge_after_detached_readback or "
            "post_claim_lv_browser_eval_projects_download_repair_profile or "
            "repair_validation_maps_legacy_post_claim_lv_browser_eval_to_download_recovery or "
            "newer_repair_lifecycle_supersedes_old_fingerprint or "
            "completed_owner_cloud_receipt_bypasses_detached_source_listing or "
            "default_owner_stream_keeps_signed_url_and_httponly_cookie_in_process or "
            "repair_validation_accepts_exact_lv_download_recovery_profile"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "2 passed\n",
            "",
        ),
        now=lambda: "2026-08-09T14:00:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == "kol_lv_download_recovery"
    assert receipt.failure_fingerprint == "3" * 64


@pytest.mark.parametrize(
    ("category", "code"),
    [
        ("source_error", "source_temporarily_unavailable"),
        ("internal_state_error", "progress_deadline_missing"),
        ("code_error", "unhandled_source_exception"),
    ],
)
def test_repair_validation_accepts_lv_text_image_source_run_profile(
    tmp_path,
    category,
    code,
):
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "lv_text_image",
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": category,
        "code": code,
        "stage": "source_run",
        "targeted_test_profile": "kol_lv_text_image_source_run",
    }

    assert service._expected_profile(context) == "kol_lv_text_image_source_run"


def test_repair_validation_accepts_lv_household_context_profile(tmp_path):
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "lv_text_image",
        "category": "provider_error",
        "code": "lianghui_mcp_request_failed",
        "stage": "household_context",
        "targeted_test_profile": "kol_lv_text_image_household_context",
    }
    assert service._expected_profile(context) == "kol_lv_text_image_household_context"
    with pytest.raises(ProgressContractError):
        service._expected_profile({**context, "code": "unrelated_error"})


def test_repair_validation_rejects_unrelated_lv_internal_state_error(tmp_path):
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "lv_text_image",
        "category": "internal_state_error",
        "code": "unrelated_state_error",
        "stage": "source_run",
        "targeted_test_profile": "kol_lv_text_image_source_run",
    }

    with pytest.raises(ProgressContractError):
        service._expected_profile(context)


@pytest.mark.parametrize(
    ("category", "code"),
    [
        ("transport_error", "opencli_command_failed"),
        ("timeout", "opencli_timeout"),
    ],
)
def test_repair_validation_accepts_lv_text_image_browser_open_profile(
    tmp_path,
    category,
    code,
):
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "lv_text_image",
        "message_id": "4" * 64,
        "content_sha256": "5" * 64,
        "failure_fingerprint": "6" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": category,
        "code": code,
        "stage": "browser_open",
        "targeted_test_profile": "kol_lv_text_image_browser_open",
    }

    # The same profile is reused for each newly fingerprinted pre-claim retry.
    assert service._expected_profile(context) == (
        "kol_lv_text_image_browser_open"
    )


@pytest.mark.parametrize(
    "declared_profile",
    [
        "kol_subscription_video_source_acquisition",
        "kol_subscription_video_source_recovery",
    ],
)
def test_repair_validation_accepts_subscription_video_source_alias_profile(
    tmp_path,
    declared_profile,
):
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "subscription_video",
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "item_error",
        "code": "item_processing_failed",
        "stage": "source_acquisition",
        "targeted_test_profile": declared_profile,
    }

    assert service._expected_profile(context) == "kol_subscription_video_source_run"
    canonical_context = {
        **context,
        "targeted_test_profile": "kol_subscription_video_source_run",
    }
    assert service._expected_profile(canonical_context) == (
        "kol_subscription_video_source_run"
    )


@pytest.mark.parametrize(
    "declared_profile",
    [
        "kol_subscription_video_cloud_enrichment",
        "kol_subscription_video_source_run",
    ],
)
def test_repair_validation_accepts_subscription_video_cloud_enrichment_profile(
    tmp_path,
    declared_profile,
):
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "subscription_video",
        "message_id": "7" * 64,
        "content_sha256": "8" * 64,
        "failure_fingerprint": "9" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "internal_state_error",
        "code": "progress_deadline_missing",
        "stage": "cloud_enrichment",
        "targeted_test_profile": declared_profile,
    }

    assert service._expected_profile(context) == (
        "kol_subscription_video_source_run"
    )


@pytest.mark.parametrize("changed_field", ["adapter", "category", "code", "stage"])
def test_repair_validation_rejects_unrelated_native_input_failure(tmp_path, changed_field):
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "subscription_video",
        "category": "provider_contract_error",
        "code": "lv_native_click_not_delivered",
        "stage": "cloud_transfer_confirmation",
        "targeted_test_profile": "kol_subscription_video_source_run",
    }
    context[changed_field] = "unrelated"
    with pytest.raises(ProgressContractError, match="no repository-owned targeted test profile"):
        service._expected_profile(context)


def test_repair_validation_accepts_subscription_private_listing_profile(
    tmp_path,
) -> None:
    context = {
        "adapter": "subscription_video",
        "message_id": "4" * 64,
        "content_sha256": "5" * 64,
        "failure_fingerprint": "6" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "incomplete_scan",
        "code": "private_listing_incomplete",
        "stage": "private_listing_validation",
        "targeted_test_profile": (
            "kol_subscription_video_private_listing_validation"
        ),
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == (
            "rev-parse",
            "--verify",
            "origin/main^{commit}",
        ):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/subscription_video.py\n"
                    "tests/test_kol_subscription_video.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                (
                    "Repair private listing\n\n"
                    f"Repair-Fingerprint: {'6' * 64}\n"
                ),
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_subscription_video.py",
        "tests/test_kol_daily.py",
        "tests/test_kol_repair_validation.py",
        "-q",
        "-k",
        (
            "private_scan_allows_slow_directory_settlement or "
            "private_scan_classifies_directory_failure or "
            "source_classifier_promotes_opencli_login_to_blocker or "
            "source_cli_narrow_runner_supports_subscription_video or "
            "repair_validation_accepts_subscription_private_listing_profile"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "5 passed\n",
            "",
        ),
        now=lambda: "2026-08-09T17:50:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == (
        "kol_subscription_video_private_listing_validation"
    )
    assert receipt.failure_fingerprint == "6" * 64


@pytest.mark.parametrize(
    "failure_code",
    ["opencli_command_failed", "opencli_cdp_timeout", "opencli_timeout"],
)
def test_repair_validation_accepts_subscription_video_browser_eval_profile(
    tmp_path,
    failure_code,
) -> None:
    context = {
        "adapter": "subscription_video",
        "message_id": "a" * 64,
        "content_sha256": "b" * 64,
        "failure_fingerprint": "c" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "transport_error",
        "code": failure_code,
        "stage": "browser_eval",
        "targeted_test_profile": "kol_subscription_video_browser_eval",
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/subscription_video.py\n"
                    "src/xiaocao/kol/writer_progress.py\n"
                    "tests/test_kol_subscription_video.py\n"
                    "tests/test_kol_repair_validation.py\n"
                    "tests/test_kol_writer_progress.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                (
                    "Chunk private listing eval\n\n"
                    f"Repair-Fingerprint: {'c' * 64}\n"
                ),
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_subscription_video.py",
        "tests/test_kol_daily.py",
        "tests/test_kol_repair_validation.py",
        "tests/test_kol_writer_progress.py",
        "-q",
        "-k",
        (
            "private_scan_chunks_recursive_eval_below_opencli_deadline or "
            "private_scan_retries_one_preclaim_browser_eval_timeout or "
            "private_scan_reloads_one_bound_shell_before_second_read or "
            "opencli_json_classifies_cdp_timeout or "
            "narrow_source_failure_keeps_seven_state_contract or "
            "source_repair_validation_accepts_pending_resume or "
            "repair_validation_accepts_subscription_video_browser_eval_profile or "
            "repair_closure_accepts_subscription_video_browser_eval_profile or "
            "repair_closure_refreshes_pending_resume or "
            "repair_resume_persists_following_repair"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "4 passed\n",
            "",
        ),
        now=lambda: "2026-08-09T22:45:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == (
        "kol_subscription_video_browser_eval"
    )
    assert receipt.failure_fingerprint == "c" * 64


@pytest.mark.parametrize(
    ("category", "code"),
    [
        ("timeout", "opencli_timeout"),
        ("transport_error", "opencli_command_failed"),
    ],
)
def test_repair_validation_accepts_subscription_video_browser_open_profile(
    tmp_path,
    category,
    code,
) -> None:
    context = {
        "adapter": "subscription_video",
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": category,
        "code": code,
        "stage": "browser_open",
        "targeted_test_profile": "kol_subscription_video_browser_open",
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/subscription_video.py\n"
                    "src/xiaocao/kol/writer_progress.py\n"
                    "tests/test_kol_subscription_video.py\n"
                    "tests/test_kol_repair_validation.py\n"
                    "tests/test_kol_writer_progress.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                "Reconcile timed-out browser open\n\n"
                f"Repair-Fingerprint: {'3' * 64}\n",
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_subscription_video.py",
        "tests/test_kol_repair_validation.py",
        "tests/test_kol_writer_progress.py",
        "-q",
        "-k",
        (
            "private_scan_retries_one_preclaim_browser_open_timeout or "
            "private_scan_retries_open_after_wrong_preclaim_readback or "
            "repair_validation_accepts_subscription_video_browser_open_profile or "
            "repair_closure_accepts_subscription_video_browser_open_profile"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "4 passed\n",
            "",
        ),
        now=lambda: "2026-08-16T17:50:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == (
        "kol_subscription_video_browser_open"
    )
    assert receipt.failure_fingerprint == "3" * 64


def test_repair_validation_accepts_subscription_video_browser_command_profile(
    tmp_path,
) -> None:
    context = {
        "adapter": "subscription_video",
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "transport_error",
        "code": "opencli_command_failed",
        "stage": "browser_command",
        "targeted_test_profile": "kol_subscription_video_browser_command",
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/subscription_video.py\n"
                    "src/xiaocao/kol/writer_progress.py\n"
                    "tests/test_kol_subscription_video.py\n"
                    "tests/test_kol_repair_validation.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                "Repair bound user tab activation\n\n"
                f"Repair-Fingerprint: {'3' * 64}\n",
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_subscription_video.py",
        "tests/test_kol_daily.py",
        "tests/test_kol_netdisk_enrichment.py",
        "tests/test_kol_repair_validation.py",
        "-q",
        "-k",
        (
            "transfer_activation_falls_back_for_bound_user_tab or "
            "lv_transfer_claim_precedes_click_and_exact_copy_readback_completes or "
            "transcript_claim_replay_rebinds_after_exact_tab_transport_failure or "
            "repair_resume_uses_originating_sweep_after_later_partial_sweep or "
            "repair_validation_accepts_subscription_video_browser_command_profile"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "3 passed\n",
            "",
        ),
        now=lambda: "2026-09-08T10:00:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == (
        "kol_subscription_video_browser_command"
    )
    assert receipt.failure_fingerprint == "3" * 64


def test_browser_tab_profile_aliases_to_subscription_video_command_profile():
    service = RepairValidationService(
        ".",
        ledger=RepairValidationLedger("repair-validation-unused.jsonl"),
    )
    profile = service._expected_profile({
        "adapter": "subscription_video",
        "category": "transport_error",
        "code": "opencli_command_failed",
        "stage": "browser_tab",
        "targeted_test_profile": "kol_subscription_video_browser_tab",
    })

    assert profile == "kol_subscription_video_browser_command"


def test_bound_player_close_uses_subscription_video_source_profile():
    service = RepairValidationService(
        ".",
        ledger=RepairValidationLedger("repair-validation-unused.jsonl"),
    )
    profile = service._expected_profile({
        "adapter": "subscription_video",
        "category": "provider_contract_error",
        "code": "bound_tab_mutation_blocked",
        "stage": "browser_tab",
        "targeted_test_profile": "kol_subscription_video_source_run",
    })

    assert profile == "kol_subscription_video_source_run"


@pytest.mark.parametrize(
    ("adapter", "failure_code"),
    [
        ("lv_text_image", "detached_mid_command"),
        # Covers the observed pre-claim OpenCLI transport failure, including
        # a later retry at the listing-evaluation stage.
        ("lv_text_image", "opencli_command_failed"),
        ("subscription_video", "detached_mid_command"),
    ],
)
def test_repair_validation_accepts_shared_lv_listing_browser_eval_profile(
    tmp_path,
    adapter,
    failure_code,
) -> None:
    context = {
        "adapter": adapter,
        "message_id": "7" * 64,
        "content_sha256": "8" * 64,
        "failure_fingerprint": "9" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "transport_error",
        "code": failure_code,
        "stage": "browser_eval",
        "targeted_test_profile": f"kol_{adapter}_browser_eval",
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/lv_subscription.py\n"
                    "tests/test_kol_lv_subscription.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                (
                    "Repair shared listing eval\n\n"
                    f"Repair-Fingerprint: {'9' * 64}\n"
                ),
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_lv_subscription.py",
        "tests/test_kol_repair_validation.py",
        "tests/test_kol_writer_progress.py",
        "-q",
        "-k",
        (
            "listing_recovers_once_after_detached_read_only_eval or "
            "existing_image_claim_uses_read_only_preview_after_zero_download_readback or "
            "new_filtered_image_claim_uses_preview_without_frontend_trigger or "
            "repair_validation_accepts_shared_lv_listing_browser_eval_profile or "
            "repair_closure_accepts_shared_lv_listing_browser_eval_profile"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "3 passed\n",
            "",
        ),
        now=lambda: "2026-08-09T19:45:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == (
        "kol_shared_lv_listing_browser_eval"
    )
    assert receipt.failure_fingerprint == "9" * 64


def test_repair_validation_maps_legacy_post_claim_lv_browser_eval_to_download_recovery(
    tmp_path,
) -> None:
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
    )
    context = {
        "adapter": "lv_text_image",
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "transport_error",
        "code": "detached_mid_command",
        "stage": "browser_eval",
        "targeted_test_profile": "kol_lv_text_image_browser_eval",
        "claim_receipt_summary": {
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    }

    assert service._expected_profile(context) == "kol_lv_download_recovery"


@pytest.mark.parametrize(
    ("adapter", "code"),
    [
        ("lv_text_image", "share_metadata_missing"),
        ("lv_text_image", "share_root_template_missing"),
        ("subscription_video", "share_directory_template_missing"),
    ],
)
def test_repair_validation_accepts_shared_lv_listing_validation_profile(
    tmp_path,
    adapter,
    code,
) -> None:
    context = {
        "adapter": adapter,
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": "incomplete_scan",
        "code": code,
        "stage": "listing_validation",
        "targeted_test_profile": f"kol_{adapter}_listing_validation",
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/lv_subscription.py\n"
                    "tests/test_kol_lv_subscription.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                (
                    "Repair shared listing validation\n\n"
                    f"Repair-Fingerprint: {'3' * 64}\n"
                ),
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_lv_subscription.py",
        "tests/test_kol_repair_validation.py",
        "tests/test_kol_writer_progress.py",
        "-q",
        "-k",
        (
            "browser_listing_recurses_without_parent_mtime_pruning_in_bounded_batches or "
            "repair_validation_accepts_shared_lv_listing_validation_profile or "
            "repair_closure_accepts_shared_lv_listing_validation_profile"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "5 passed\n",
            "",
        ),
        now=lambda: "2026-08-10T11:45:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == "kol_shared_lv_listing_validation"
    assert receipt.failure_fingerprint == "3" * 64


@pytest.mark.parametrize(
    ("category", "code", "stage", "targeted_test_profile"),
    [
        (
            "source_error",
            "source_temporarily_unavailable",
            "source_run",
            "kol_wechat_official_accounts_source_run",
        ),
        (
            "code_error",
            "unhandled_source_exception",
            "source_run",
            "kol_wechat_official_accounts_source_run",
        ),
        (
            "contract_error",
            "mailbox_response_invalid",
            "mailbox_response",
            "kol_wechat_official_accounts_source_run",
        ),
        (
            "configuration",
            "wechat_cli_missing",
            "wechat_official_scan",
            "kol_wechat_official_accounts_wechat_official_scan",
        ),
        (
            "source_error",
            "wechat_official_scan_incomplete",
            "wechat_official_scan",
            "kol_wechat_official_accounts_wechat_official_scan",
        ),
    ],
)
def test_repair_validation_accepts_wechat_official_accounts_source_profile(
    tmp_path,
    category: str,
    code: str,
    stage: str,
    targeted_test_profile: str,
) -> None:
    context = {
        "adapter": "wechat_official_accounts",
        "message_id": "4" * 64,
        "content_sha256": "5" * 64,
        "failure_fingerprint": "6" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": category,
        "code": code,
        "stage": stage,
        "targeted_test_profile": targeted_test_profile,
    }

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_daily.py",
        "tests/test_kol_wechat_official.py",
        "tests/test_kol_repair_validation.py",
        "-q",
        "-k",
        (
            "wechat_official_cli_missing_repair_resumes_remote_inbox_only or "
            "local_official_repair_preserves_capture_ownership or "
            "local_official_repair_uses_exact_item or official_exact_reconcile or mailbox_response_invalid or "
            "mailbox_connector_send_envelope or "
            "official_account_parser_uses_exact_publishers_and_url_only_metadata or "
            "official_account_reader_calls_one_stateless_combined_window or "
            "repair_validation_accepts_wechat_official_accounts_source_profile or "
            "repair_validation_accepts_wechat_official_accounts_repair_closure_alias"
        ),
    )

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "src/xiaocao/kol/writer_progress.py\n"
                    "tests/test_kol_repair_validation.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                (
                    "Register official source repair\n\n"
                    f"Repair-Fingerprint: {'6' * 64}\n"
                ),
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "3 passed\n",
            "",
        ),
        now=lambda: "2026-08-31T11:20:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == (
        "kol_wechat_official_accounts_source_run"
    )
    assert receipt.failure_fingerprint == "6" * 64


@pytest.mark.parametrize("category,code", [
    ("configuration", "wechat_cli_missing"),
    ("source_error", "wechat_official_scan_incomplete"),
])
def test_repair_validation_accepts_wechat_official_accounts_repair_closure_alias(
    tmp_path, category, code,
) -> None:
    progress = WriterProgress.repair_required(
        item_identity="wechat_official_accounts:source",
        fingerprint=FailureFingerprint(
            adapter="wechat_official_accounts",
            category=category,
            code=code,
            stage="wechat_official_scan",
            failure_revision=FAILURE_REVISION,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="7" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile=(
            "kol_wechat_official_accounts_wechat_official_scan"
        ),
        narrow_resume_surface="wechat_official_accounts:source",
        retryability="retryable",
    )
    convergence = ConvergenceLedger(
        tmp_path / "convergence.jsonl",
        now=lambda: datetime.fromisoformat("2026-08-31T11:30:00+08:00"),
    )
    convergence.record(progress, slot="2026-08-31T11:00+08:00")
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(
        RepairValidationReceipt.create(
            message_id="4" * 64,
            content_sha256="5" * 64,
            failure_fingerprint=progress.failure_fingerprint,
            failure_revision=FAILURE_REVISION,
            failure_code=code,
            failure_stage="wechat_official_scan",
            repair_revision=REPAIR_REVISION,
            target_branch="main",
            target_branch_revision=REPAIR_REVISION,
            targeted_test_profile="kol_wechat_official_accounts_source_run",
            test_command_digest="8" * 64,
            test_result_sha256="9" * 64,
            validated_at="2026-08-31T11:30:00+08:00",
        )
    )

    closure = convergence.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot="2026-08-31T11:00+08:00",
    )

    assert closure["event"] == "repair_closed"
    assert closure["repair_receipt"]["targeted_test_profile"] == (
        "kol_wechat_official_accounts_source_run"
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
            "input_error",
            "native_playback_input_timeout",
            "native_playback_input",
            "kol_xiaocao_wechat_live_native_playback_input",
        ),
        (
            "code_error",
            "unhandled_source_exception",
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
            "contract_error",
            "capture_cleanup_readback_required",
            "compressed_capture",
            "kol_xiaocao_wechat_live_compressed_capture",
        ),
        (
            "internal_state_error",
            "progress_deadline_missing",
            "cloud_handoff",
            "kol_xiaocao_wechat_live_cloud_handoff",
        ),
    ],
)
def test_repair_validation_accepts_xiaocao_wechat_source_profile(
    tmp_path,
    category,
    code,
    stage,
    targeted_test_profile,
) -> None:
    context = {
        "adapter": "xiaocao_wechat_live",
        "message_id": "7" * 64,
        "content_sha256": "8" * 64,
        "failure_fingerprint": "9" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": category,
        "code": code,
        "stage": stage,
        "targeted_test_profile": targeted_test_profile,
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    "scripts/kol_daily.py\n"
                    "src/xiaocao/kol/daily.py\n"
                    "src/xiaocao/kol/xiaocao_wechat.py\n"
                    "src/xiaocao/kol/writer_progress.py\n"
                    "tests/test_kol_daily.py\n"
                    "tests/test_kol_repair_validation.py\n"
                    "tests/test_kol_xiaocao_wechat.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                (
                    "Repair Xiaocao source resume\n\n"
                    f"Repair-Fingerprint: {'9' * 64}\n"
                ),
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_capture.py",
        "tests/test_kol_daily.py",
        "tests/test_kol_repair_validation.py",
        "tests/test_kol_xiaocao_live.py",
        "tests/test_kol_xiaocao_wechat.py",
        "tests/test_kol_writer_progress.py",
        "tests/test_kol_recorded_recovery.py",
        "tests/test_kol_recorded_terminal_repair.py",
        "tests/test_kol_replay_catalog.py",
        "tests/test_kol_catalogue_source.py",
        "-q",
        "-k",
        (
            "source_cli_narrow_runner_supports_xiaocao_wechat_live or "
            "shared_fingerprint_closes_and_resumes_only_exact_source or "
            "same_surface_distinct_items_fail_closed or "
            "exact_xiaocao_no_update_requires_completed_original or "
            "legacy_surface_selector_ignores_newer_unrelated_closure or "
            "exact_xiaocao_handoff_effect_count_tracks_receipt or "
            "expiry_proof or paused_liuguan or "
            "native_input_timeout or "
            "native_input_reads_long_utf8_reply_without_truncation or "
            "xiaoetong_recorded_video_source_identity_is_stable or "
            "recorded_video_capture_uses_file_binding_not_stale_live_context or "
            "start_with_recorded_video_page_arms_file_bound_capture_without_source_job or "
            "start_rejects_recorded_video_without_media_file_binding or "
            "start_classifies_sniffer_candidate_baseline_failure or "
            "native_playback_preserves_unbound_live_wait_without_accepting_media or "
            "native_playback_reconciles_only_unaccepted_global_observation or "
            "recorded_video_page_arms_bound_capture or "
            "existing_recorded_video_page_resolves_media_file_before_arming or "
            "runtime_initialization_defers_lianghui_config or "
            "narrow_source_user_action_keeps_seven_state_contract or "
            "source_repair_resume_follows_bound_xiaocao_cloud_handoff or "
            "repair_validation_accepts_xiaocao_wechat_source_profile or "
            "new_source_account_login_redirect_resolves_exact_page or "
            "bound_provider_block_waits_for_the_same_page or "
            "unbound_provider_block_fails_closed or "
            "account_login_state_is_authoritative_when_page_url_stays_bound or "
            "cloud_handoff_wait_has_durable_poll_deadline or "
            "compressed_capture_wait_has_durable_poll_deadline or "
            "advance_rechecks_historical_cleanup_without_stopping_shared_capture or "
            "pending_cloud_handoff_resumes_exact_job_after_stale_playback_state or "
            "repair_closure_accepts_xiaocao_wechat_source_profile or recorded or catalog or terminal or pending_preparation or reconciled_preparation"
        ),
    )
    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: CompletedProcess(
            command,
            0 if command == expected_command else 1,
            "2 passed\n",
            "",
        ),
        now=lambda: "2026-08-10T09:10:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == "kol_xiaocao_wechat_live_source_run"
    assert receipt.failure_fingerprint == "9" * 64


@pytest.mark.parametrize(
    ("category", "code", "stage", "declared_profile", "changed_source"),
    (
        (
            "code_error",
            "unhandled_source_exception",
            "source_run",
            "kol_subscription_video_source_run",
            "src/xiaocao/kol/writer_progress.py",
        ),
        (
            "source_error",
            "source_temporarily_unavailable",
            "source_run",
            "kol_subscription_video_source_run",
            "src/xiaocao/kol/writer_progress.py",
        ),
        (
            "internal_state_error",
            "cloud_transfer_unobserved_reconciled_absent",
            "source_run",
            "kol_subscription_video_source_run",
            "src/xiaocao/kol/subscription_video.py",
        ),
        (
            "internal_state_error",
            "cloud_transfer_unobserved_reconciled_absent",
            "source_run",
            "kol_subscription_video_source_run",
            "src/xiaocao/kol/daily.py",
        ),
        (
            "provider_contract_error",
            "lv_transfer_response_unobserved_legacy",
            "cloud_transfer_confirmation",
            "kol_subscription_video_cloud_transfer_confirmation",
            "src/xiaocao/kol/writer_progress.py",
        ),
        (
            "provider_contract_error",
            "lv_native_click_not_delivered",
            "cloud_transfer_confirmation",
            "kol_subscription_video_source_run",
            "src/xiaocao/kol/writer_progress.py",
        ),
        (
            "provider_contract_error",
            "cloud_transfer_pretrigger_failed",
            "cloud_transfer_confirmation",
            "kol_subscription_video_source_run",
            "src/xiaocao/kol/subscription_video.py",
        ),
    ),
)
def test_repair_validation_accepts_subscription_video_source_run_profile(
    tmp_path,
    category: str,
    code: str,
    stage: str,
    declared_profile: str,
    changed_source: str,
) -> None:
    context = {
        "adapter": "subscription_video",
        "message_id": "1" * 64,
        "content_sha256": "2" * 64,
        "failure_fingerprint": "3" * 64,
        "failure_revision": FAILURE_REVISION,
        "category": category,
        "code": code,
        "stage": stage,
        "targeted_test_profile": declared_profile,
    }

    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(
                command,
                0,
                (
                    f"{changed_source}\n"
                    "tests/test_kol_repair_validation.py\n"
                ),
                "",
            )
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(
                command,
                0,
                (
                    "Register subscription source repair\n\n"
                    f"Repair-Fingerprint: {'3' * 64}\n"
                ),
                "",
            )
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    expected_command_prefix = (
        "env",
        "PYTHONPATH=src",
        ".venv/bin/python",
        "-m",
        "pytest",
        "tests/test_kol_subscription_video.py",
        "tests/test_kol_decisions.py",
        "tests/test_kol_daily.py",
        "tests/test_kol_netdisk_enrichment.py",
        "tests/test_kol_repair_validation.py",
        "tests/test_kol_writer_progress.py",
        "-q",
        "-k",
    )
    required_cases = {
        "transfer_activation_falls_back_for_bound_user_tab",
        "transfer_bound_tab_recovery_fails_closed",
        "repair_validation_rejects_unrelated_native_input_failure",
        "lv_transfer_claim_precedes_click_and_exact_copy_readback_completes",
        "lv_transfer_lost_native_input_is_repair_not_provider_attempt",
        "lv_transfer_unobserved_toast_waits_for_bound_receipt",
        "transcript_claim_replay_never_repeats_generation_interaction",
        "source_repair_validation_accepts_pending_resume",
        "repair_resume_persists_following_repair",
    }

    def run_tests(command: tuple[str, ...]) -> CompletedProcess[str]:
        assert command[:-1] == expected_command_prefix
        assert required_cases <= set(command[-1].split(" or "))
        return CompletedProcess(command, 0, "7 passed\n", "")

    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=run_tests,
        now=lambda: "2026-08-10T23:30:00+08:00",
    )

    receipt = service.validate(context, repair_revision=REPAIR_REVISION)

    assert receipt.targeted_test_profile == "kol_subscription_video_source_run"
    assert receipt.failure_fingerprint == "3" * 64


def test_repair_validation_rejects_unpushed_or_failed_repair(tmp_path) -> None:
    def unpushed_git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{FAILURE_REVISION}\n", "")
        if command[:2] == ("merge-base", "--is-ancestor"):
            return CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=unpushed_git,
        test_runner=lambda command: pytest.fail("tests must not run"),
    )

    with pytest.raises(ProgressContractError, match="not pushed"):
        service.validate(_context(), repair_revision=REPAIR_REVISION)


def test_repair_validation_rejects_unrelated_commit_before_tests(tmp_path) -> None:
    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == (
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            REPAIR_REVISION,
        ):
            return CompletedProcess(command, 0, "docs/unrelated.md\n", "")
        raise AssertionError(command)

    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: pytest.fail("tests must not run"),
    )

    with pytest.raises(ProgressContractError, match="unrelated"):
        service.validate(_context(), repair_revision=REPAIR_REVISION)


@pytest.mark.parametrize(
    ("changed_files", "message", "expected"),
    [
        (
            "src/xiaocao/kol/mailbox.py\n",
            f"Repair\n\nRepair-Fingerprint: {'e' * 64}\n",
            "targeted regression",
        ),
        (
            "src/xiaocao/kol/mailbox.py\ntests/test_kol_mailbox.py\n",
            "Repair without binding\n",
            "failure fingerprint",
        ),
    ],
)
def test_repair_validation_requires_regression_and_fingerprint_trailer(
    tmp_path,
    changed_files: str,
    message: str,
    expected: str,
) -> None:
    def git(command: tuple[str, ...]) -> CompletedProcess[str]:
        if command == ("branch", "--show-current"):
            return CompletedProcess(command, 0, "main\n", "")
        if command == ("rev-parse", "--verify", "HEAD^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command == ("rev-parse", "--verify", "origin/main^{commit}"):
            return CompletedProcess(command, 0, f"{REPAIR_REVISION}\n", "")
        if command[:2] == ("diff-tree", "--no-commit-id"):
            return CompletedProcess(command, 0, changed_files, "")
        if command == ("show", "-s", "--format=%B", REPAIR_REVISION):
            return CompletedProcess(command, 0, message, "")
        raise AssertionError(command)

    service = RepairValidationService(
        tmp_path,
        ledger=RepairValidationLedger(tmp_path / "repair-validation.jsonl"),
        git_runner=git,
        test_runner=lambda command: pytest.fail("tests must not run"),
    )

    with pytest.raises(ProgressContractError, match=expected):
        service.validate(_context(), repair_revision=REPAIR_REVISION)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("adapter", "subscription_video"),
        ("targeted_test_profile", "kol_xiaocao_wechat_live_native_playback_input"),
        ("category", "input_error"),
        ("code", "unrelated_exception"),
        ("stage", "native_playback_input"),
    ],
)
def test_repair_validation_accepts_xiaocao_wechat_source_profile_legacy_exact(field, value):
    from xiaocao.kol.writer_progress import _canonical_xiaocao_wechat_source_repair_profile

    context = dict(
        adapter="xiaocao_wechat_live",
        targeted_test_profile="kol_xiaocao_wechat_live_source_run",
        category="code_error",
        code="unhandled_source_exception",
        stage="source_run",
    )
    assert _canonical_xiaocao_wechat_source_repair_profile(context) == context["targeted_test_profile"]
    context[field] = value
    assert _canonical_xiaocao_wechat_source_repair_profile(context) is None


def test_native_window_close_repair_profile_is_exact():
    from xiaocao.kol.writer_progress import _canonical_xiaocao_wechat_source_repair_profile
    context = dict(adapter="xiaocao_wechat_live", targeted_test_profile="kol_xiaocao_wechat_live_native_playback_window_close", category="input_error", code="native_playback_window_close_unverified", stage="native_playback_window_close")
    assert _canonical_xiaocao_wechat_source_repair_profile(context) == "kol_xiaocao_wechat_live_source_run"
    context["code"] = "unrelated"
    assert _canonical_xiaocao_wechat_source_repair_profile(context) is None


def test_uploader_foreground_profile_rejects_uncertain_attachment():
    from xiaocao.kol.writer_progress import _canonical_xiaocao_wechat_source_repair_profile
    context = dict(adapter="xiaocao_wechat_live", targeted_test_profile="kol_xiaocao_wechat_live_upload_foreground", category="transport_error", code="upload_foreground_failed", stage="upload_foreground")
    from xiaocao.kol.writer_progress import TARGETED_REPAIR_TESTS
    assert _canonical_xiaocao_wechat_source_repair_profile(context) == context["targeted_test_profile"]
    assert "tests/test_kol_repair_validation.py" in TARGETED_REPAIR_TESTS[context["targeted_test_profile"]]
    context["code"] = "upload_attachment_uncertain"
    assert _canonical_xiaocao_wechat_source_repair_profile(context) is None
