from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import termios
from subprocess import CompletedProcess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import kol_daily as kol_daily_script
from scripts.kol_daily import (
    _classified_narrow_source,
    _classified_source,
    _latest_lv_video_goal,
    _load_household_context_with_retry,
    _lv_publication_context,
    _persisted_validated_bundle,
    _read_agent_json,
    _standalone_writer_result,
    _source_cli_narrow_runner,
    _source_repair_context,
    _source_repair_validation_progress,
    _transcript_audit_contract,
    _verify_rollout_evidence,
    _video_publication_context,
    DailyRuntime,
    SemanticInputUnavailable,
)
from xiaocao.kol.daily import (
    _reviewed_author_pronoun_updates,
    build_classification_backfill_candidate,
    build_initial_projection_candidate,
    build_triggered_evaluation_candidate,
    DailyCoordinator,
    DailyError,
    DailyPublicationContext,
    DailyPublicationPipeline,
    initial_projection_terminal,
    TransientSourceError,
    triggered_evaluation_terminal,
    UserActionBlocker,
    VIEWPOINT_EVALUATION_STATUSES,
)
from xiaocao.kol.enrichment_types import (
    EnrichmentDiagnosticError,
    EnrichmentError,
)
from xiaocao.kol._shared import DecisionError
from xiaocao.kol.household import LiangHuiMcpError
from xiaocao.kol.mailbox import MailboxLedger
from xiaocao.kol.publication import (
    PublicationLedger,
    build_record,
    publication_id_for_source,
    publication_thesis_id,
    record_content_sha256,
    report_id,
    viewpoint_id,
)
from xiaocao.kol.semantic_bundle import SemanticBundleError
from xiaocao.kol.writer_progress import (
    FailureFingerprint,
    RepairValidationLedger,
    RepairValidationReceipt,
    RolloutReadback,
    WriterProgress,
    affected_set_digest,
    normalize_source_result,
)


@pytest.mark.parametrize("inherited_tool", ["none", "opencli", "npx"])
def test_remote_source_runtime_restores_opencli_without_login_shell(
    tmp_path, monkeypatch, inherited_tool,
):
    from xiaocao.kol.lv_subscription import LvSubscriptionService

    home = tmp_path / "home"
    node_bin = home / ".nvm/versions/node/v20.3.1/bin"
    node_bin.mkdir(parents=True)
    for name in ("node", "npx"):
        tool = node_bin / name
        tool.write_text('#!/bin/sh\necho \'{"origin":"nvm"}\'\n')
        tool.chmod(0o755)
    for version, names in (("v9.0.0", ("node", "npx")), ("v99.0.0", ("node",))):
        candidate = home / ".nvm/versions/node" / version / "bin"
        candidate.mkdir(parents=True)
        for name in names:
            tool = candidate / name
            tool.write_text('#!/bin/sh\necho \'{"origin":"wrong-runtime"}\'\n')
            tool.chmod(0o755)
    inherited = tmp_path / "inherited"
    inherited.mkdir()
    if inherited_tool != "none":
        tool = inherited / inherited_tool
        tool.write_text('#!/bin/sh\necho \'{"origin":"inherited"}\'\n')
        tool.chmod(0o755)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("PATH", str(inherited))
    monkeypatch.setattr(
        kol_daily_script, "capture_runtime_environment", lambda: {"PATH": str(inherited)},
    )
    monkeypatch.setenv("CODEX_THREAD_ID", "runtime-thread-unchanged")
    monkeypatch.setenv("CODEX_AUTOMATION_ID", "xiaocao-kol-hourly-low-bandwidth-operation")
    runtime = DailyRuntime(SimpleNamespace(output_dir=tmp_path / "daily"))
    runtime._lv_service = LvSubscriptionService(tmp_path / "lv")
    result = runtime._lv_service_for_sweep()._opencli_json("fixture", "state", profile=None)
    assert result == {"origin": "nvm" if inherited_tool == "none" else "inherited"}
    assert os.environ["PATH"].split(os.pathsep)[0] == str(inherited)
    assert os.environ["CODEX_THREAD_ID"] == "runtime-thread-unchanged"
    assert os.environ["CODEX_AUTOMATION_ID"] == "xiaocao-kol-hourly-low-bandwidth-operation"


class Clock:
    def __init__(self, value: str):
        self.value = datetime.fromisoformat(value)

    def __call__(self) -> datetime:
        return self.value


@pytest.fixture(autouse=True)
def isolated_capture_companion(monkeypatch, tmp_path):
    """CLI tests must never use the workstation's deployed downloader."""
    from contextlib import nullcontext
    from xiaocao.kol import human_playback

    monkeypatch.setattr(kol_daily_script, "DEFAULT_XIAOCAO_WECHAT_OUTPUT", tmp_path / "xiaocao" / "subscription")
    monkeypatch.setattr(human_playback, "human_capture_network_owner", lambda path: nullcontext())
    monkeypatch.setattr(kol_daily_script, "_run_liuguan_local_companion", lambda: {"status": "disabled"})
    monkeypatch.setattr(kol_daily_script, "_finish_liuguan_local_companion", lambda result: {"status": "disabled"})


@pytest.mark.parametrize("status", ["completed", "degraded", "outside_window"])
def test_capture_local_finishes_xiaocao_before_liuguan(tmp_path, monkeypatch, status):
    calls = []

    class Coordinator:
        def __init__(self, output):
            pass

        def run(self, sources, **kwargs):
            assert kwargs["allow_early_start"] is True
            assert kwargs["automation_slot_start"] == datetime.fromisoformat("2026-11-01T07:00:00+08:00")
            calls.append("xiaocao")
            return {"status": status, "silent": True}

    monkeypatch.setenv("XIAOCAO_AUTOMATION_HOUR_START_AT", "2026-11-01T07:00:00+08:00")
    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", Coordinator)
    monkeypatch.setattr(DailyRuntime, "reconcile_local_mailbox", lambda self: [])
    monkeypatch.setattr(kol_daily_script, "_follow_cloud_handoff", lambda *a, **kw: calls.append("handoff"))
    monkeypatch.setattr(kol_daily_script, "_run_liuguan_local_companion", lambda: calls.append("liuguan") or {"status": "completed"})
    monkeypatch.setattr(kol_daily_script, "_finish_liuguan_local_companion", lambda result: calls.append("cleanup") or {"status": "completed"})
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "capture-local", "--output-dir", str(tmp_path)])
    assert kol_daily_script.main() == 0
    assert calls == ["xiaocao", "handoff"] + ([] if status == "outside_window" else ["liuguan", "cleanup"])


def test_capture_follow_keeps_one_identity_through_download_upload_and_mailbox(monkeypatch):
    def waiting(stage, identity="source-1"):
        return {"waiting_items": [{
            "identity": identity, "capture_job_id": "capture-1",
            "stage": stage, "status": "downloading" if stage == "compressed_capture" else "upload_claimed",
        }]}

    calls = []
    outcomes = iter([waiting("compressed_capture"), waiting("cloud_handoff")])
    runtime = SimpleNamespace(
        xiaocao_wechat=lambda **kwargs: (calls.append(kwargs) or next(outcomes)),
        xiaocao_cloud_handoff=lambda *args: (calls.append(args) or {"handoff_dispatched": True}),
    )
    monkeypatch.setattr(kol_daily_script, "_cloud_handoff_sleep", lambda _: None)
    assert kol_daily_script._follow_cloud_handoff(runtime, waiting("compressed_capture")) == {
        "handoff_dispatched": True,
    }
    assert calls == [{"only_identity": "source-1"}, {"only_identity": "source-1"}, ("source-1", "capture-1")]


def test_capture_follow_rejects_identity_change_and_never_repeats_playback(monkeypatch):
    waiting = {"waiting_items": [{
        "identity": "source-1", "capture_job_id": "capture-1",
        "stage": "compressed_capture", "status": "awaiting_playback",
    }]}
    runtime = SimpleNamespace(xiaocao_wechat=lambda **_: pytest.fail("must not reopen playback"))
    assert kol_daily_script._follow_cloud_handoff(runtime, waiting) is None
    waiting["waiting_items"][0]["status"] = "downloading"
    runtime.xiaocao_wechat = lambda **_: {"waiting_items": [{
        **waiting["waiting_items"][0], "capture_job_id": "different-capture",
    }]}
    monkeypatch.setattr(kol_daily_script, "_cloud_handoff_sleep", lambda _: None)
    with pytest.raises(DailyError, match="lost its running download binding"):
        kol_daily_script._follow_cloud_handoff(runtime, waiting)


def test_persisted_validated_bundle_is_reused(tmp_path):
    bundle_path = tmp_path / "validated_bundle.json"
    bundle_path.write_text("{}", encoding="utf-8")

    assert _persisted_validated_bundle({"artifact_dir": str(tmp_path)}) == (
        bundle_path.resolve()
    )
    assert _persisted_validated_bundle({}) is None


def test_capture_follow_retains_retrying_source_then_returns_playback_wait(monkeypatch):
    def waiting(status):
        return {"waiting_items": [{"identity": "source", "capture_job_id": "capture",
                                   "stage": "compressed_capture", "status": status}]}
    outcomes = iter([waiting("awaiting_capture"), waiting("awaiting_playback")])
    runtime = SimpleNamespace(xiaocao_wechat=lambda **_: next(outcomes))
    monkeypatch.setattr(kol_daily_script, "_cloud_handoff_sleep", lambda _: None)
    assert kol_daily_script._follow_cloud_handoff(runtime, waiting("downloading")) == waiting("awaiting_playback")


def test_official_writer_reuses_persisted_bundle_without_stdin(
    monkeypatch,
    tmp_path,
):
    bundle_path = tmp_path / "analysis_requests" / "validated_bundle.json"
    bundle_path.parent.mkdir(parents=True)
    bundle_path.write_text("validated", encoding="utf-8")
    decision_result = tmp_path / "decision.json"
    decision_result.write_text("{}", encoding="utf-8")
    observed = {}

    item = {
        "handoff_id": "handoff-1",
        "source_identity": "source-1",
        "publication_version": "version-1",
        "kol_id": "kol-1",
        "published_at": "2026-08-22T00:00:00+08:00",
        "received_at": "2026-08-22T00:01:00+08:00",
        "title": "标题",
        "author": "作者",
        "status": "evidence_ready",
        "evidence_path": str(tmp_path / "evidence.md"),
        "evidence_sha256": "e" * 64,
    }
    Path(item["evidence_path"]).write_text("证据", encoding="utf-8")

    class FakeInbox:
        def __init__(self, *_args, **_kwargs):
            pass

        @staticmethod
        def pending_items():
            return [item]

        @staticmethod
        def acquire(value, *, acquirer):
            return value

        @staticmethod
        def prepare_image_request(_item):
            return None

        @staticmethod
        def materialize_evidence(value):
            return value

        @staticmethod
        def prepare_analysis_request(_item):
            return {
                "artifact_dir": str(bundle_path.parent),
                "analysis_request_path": str(tmp_path / "request.json"),
            }

        @staticmethod
        def decide(_item, *, bundle_path, pipeline, sender):
            observed["bundle_path"] = bundle_path
            return {"decision_result_path": str(decision_result)}

    class FakeAcquirer:
        def __init__(self, *_args, **_kwargs):
            pass

    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)
    monkeypatch.setattr(
        kol_daily_script,
        "OfficialAccountOpenCliAcquirer",
        FakeAcquirer,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_require_canonical_semantic_artifact",
        lambda path, _request: path,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_sender",
        lambda: None,
        raising=False,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
        opencli_profile=None,
    )
    runtime._terminal = lambda path: {"decision_result_path": str(path)}
    runtime._pipeline = lambda _context: None

    result = runtime.wechat_official()

    assert result["status"] == "completed"
    assert observed["bundle_path"] == bundle_path


def test_transcript_audit_contract_exposes_exact_character_thirds():
    contract = _transcript_audit_contract({
        "transcript_character_count": 4641,
    })
    assert {key: value for key, value in contract.items() if key != "audit_template"} == {
        "character_count": 4641,
        "excerpt_rule": "exact_contiguous_substring",
        "normalization": "none",
        "ranges": [
            {
                "position": "opening",
                "start_char_inclusive": 0,
                "end_char_exclusive": 1547,
            },
            {
                "position": "middle",
                "start_char_inclusive": 1547,
                "end_char_exclusive": 3094,
            },
            {
                "position": "ending",
                "start_char_inclusive": 3094,
                "end_char_exclusive": 4641,
            },
        ],
    }


def test_transcript_audit_ranges_use_persisted_text_with_trailing_newline(tmp_path):
    text = "文" * 5094 + "\n"
    path = tmp_path / "transcript.txt"
    path.write_text(text, encoding="utf-8")
    contract = _transcript_audit_contract({
        "transcript_character_count": 5094,
        "transcript_path": str(path),
        "transcript_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    })
    assert contract["character_count"] == len(text)
    for index, row in enumerate(contract["ranges"]):
        assert len(text) * index / 3 <= row["start_char_inclusive"] < len(text) * (index + 1) / 3

    path.write_text(text + "changed", encoding="utf-8")
    with pytest.raises(DailyError, match="hash mismatch"):
        _transcript_audit_contract({
            "transcript_path": str(path),
            "transcript_sha256": hashlib.sha256(text.encode()).hexdigest(),
        })


def _close_validated_repair(
    coordinator: DailyCoordinator,
    progress: WriterProgress,
    *,
    tmp_path: Path,
    slot: str,
) -> None:
    failure = progress.failure
    validation = RepairValidationLedger(tmp_path / "repair-validation.jsonl")
    receipt = validation.append(RepairValidationReceipt.create(
        message_id="c" * 64,
        content_sha256="d" * 64,
        failure_fingerprint=progress.failure_fingerprint,
        failure_revision=failure["failure_revision"],
        failure_code=failure["code"],
        failure_stage=failure["stage"],
        repair_revision="b" * 40,
        target_branch="main",
        target_branch_revision="b" * 40,
        targeted_test_profile=progress.details["targeted_test_profile"],
        test_command_digest="e" * 64,
        test_result_sha256="f" * 64,
        validated_at="2026-08-08T08:40:00+08:00",
    ))
    coordinator.convergence.close_repair(
        progress.failure_fingerprint,
        repair_receipt=receipt,
        validation_ledger=validation,
        slot=slot,
    )


def test_standalone_writer_result_keeps_seven_state_contract():
    terminal = _standalone_writer_result(
        "viewpoint_maintenance",
        lambda: {"status": "no_update"},
    )
    assert terminal["writer_progress"]["status"] == "terminal"


def test_narrow_source_no_update_keeps_seven_state_contract(monkeypatch):
    monkeypatch.setattr(kol_daily_script, "_writer_failure_revision", lambda: "a" * 40)

    result = _classified_narrow_source(
        "lv_text_image",
        lambda surface: {"status": "no_update", "surface": surface},
    )("lv_text_image:item-1")

    assert result["surface"] == "lv_text_image:item-1"
    assert result["writer_progress"]["status"] == "terminal"
    assert result["resume_policy"] == "stop"

    user_action = _standalone_writer_result(
        "wechat_official_accounts",
        lambda: (_ for _ in ()).throw(
            UserActionBlocker("captcha", "完成验证码")
        ),
    )
    assert user_action["writer_progress"]["status"] == (
        "user_action_required"
    )

    repair = _standalone_writer_result(
        "viewpoint_maintenance",
        lambda: (_ for _ in ()).throw(RuntimeError("internal")),
    )
    assert repair["writer_progress"]["status"] == "repair_required"


def test_narrow_source_failure_keeps_seven_state_contract(monkeypatch):
    monkeypatch.setattr(kol_daily_script, "_writer_failure_revision", lambda: "a" * 40)

    result = _classified_narrow_source(
        "subscription_video",
        lambda _surface: (_ for _ in ()).throw(
            TransientSourceError(
                "private listing unavailable",
                category="timeout",
                code="private_directory_load_timeout",
                stage="private_listing_validation",
            )
        ),
    )("subscription_video:source")

    assert result["writer_progress"]["status"] == "wait_until"
    assert result["writer_progress"]["next_action"] == "resume_after_deadline"
    assert result["writer_progress"]["code"] == (
        "private_directory_load_timeout"
    )


def test_narrow_source_user_action_keeps_seven_state_contract(monkeypatch):
    monkeypatch.setattr(kol_daily_script, "_writer_failure_revision", lambda: "a" * 40)

    result = _classified_narrow_source(
        "xiaocao_wechat_live",
        lambda _surface: (_ for _ in ()).throw(
            UserActionBlocker("xiaocao-login", "完成小鹅通账号登录")
        ),
    )("xiaocao_wechat_live:source")

    assert result["writer_progress"]["status"] == "user_action_required"
    assert result["writer_progress"]["next_action"] == "await_user_action"
    assert result["writer_progress"]["blocker_identity"] == "xiaocao-login"
    assert result["writer_progress"]["action"] == "完成小鹅通账号登录"


def test_source_cli_narrow_runner_supports_subscription_video():
    subscription = lambda surface: {"surface": surface}
    runtime = SimpleNamespace(
        lv_narrow_resume=lambda surface: {"lv": surface},
        videos_narrow_resume=subscription,
    )

    assert _source_cli_narrow_runner(
        runtime,
        "subscription_video",
    ) is subscription


def test_source_cli_narrow_runner_supports_wechat_official_accounts():
    official = lambda surface: {"surface": surface}
    runtime = SimpleNamespace(
        lv_narrow_resume=lambda surface: {"lv": surface},
        videos_narrow_resume=lambda surface: {"video": surface},
        wechat_official_narrow_resume=official,
    )

    assert _source_cli_narrow_runner(
        runtime,
        "wechat_official_accounts",
    ) is official


@pytest.mark.parametrize("command,extra", [
    ("prepare-trading-sources", ["--publication-key", "example"]),
    ("capture-local", []),
    ("resume-source-repair", ["--source-adapter", "subscription_video"]),
])
def test_local_capture_flag_rejects_other_business_entries(monkeypatch, command, extra):
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", command, "--local-capture", *extra])
    monkeypatch.setattr(kol_daily_script, "DailyRuntime", lambda *args: pytest.fail("business entered"))
    with pytest.raises(SystemExit) as exc:
        kol_daily_script.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("failure_code", [
    "source_temporarily_unavailable",
    "wechat_official_scan_incomplete",
])
def test_local_official_repair_preserves_capture_ownership(monkeypatch, failure_code):
    calls = []
    runtime = SimpleNamespace(
        args=SimpleNamespace(local_capture=True),
        wechat_official_local=lambda: calls.append("local_capture") or {"status": "no_update"},
        wechat_official_narrow_resume=lambda surface: (_ for _ in ()).throw(
            AssertionError("local repair must not start the remote writer")
        ),
    )
    monkeypatch.setattr(kol_daily_script, "_writer_failure_revision", lambda: "a" * 40)
    result = kol_daily_script._resume_source_repair_outcome(
        runtime, "wechat_official_accounts", "wechat_official_accounts:source",
        failure_code=failure_code,
    )
    assert calls == ["local_capture"]
    assert result["status"] == "no_update"
    with pytest.raises(DailyError):
        _source_cli_narrow_runner(runtime, "wechat_official_accounts")(
            "wechat_official_accounts:unrelated-article"
        )
    assert calls == ["local_capture"]


def test_wechat_official_cli_missing_repair_resumes_remote_inbox_only(
    monkeypatch,
):
    calls = []

    def remote_inbox(surface):
        calls.append(("remote_inbox", surface))
        return {"status": "no_update"}

    def local_scan():
        calls.append(("local_scan", None))
        raise AssertionError("remote repair must not start local WeChat scan")

    runtime = SimpleNamespace(
        lv_narrow_resume=lambda surface: {"lv": surface},
        videos_narrow_resume=lambda surface: {"video": surface},
        wechat_official_narrow_resume=remote_inbox,
        wechat_official_local=local_scan,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_writer_failure_revision",
        lambda: "a" * 40,
    )

    result = kol_daily_script._resume_source_repair_outcome(
        runtime,
        "wechat_official_accounts",
        "wechat_official_accounts:source",
        failure_code="wechat_cli_missing",
    )

    assert calls == [
        ("remote_inbox", "wechat_official_accounts:source")
    ]
    assert result["status"] == "no_update"
    assert result["writer_progress"]["status"] == "terminal"
    assert result["writer_progress"]["next_action"] == "stop"


def test_source_cli_structured_input_binding_supports_exact_lv_item(
    tmp_path,
    monkeypatch,
):
    identity = "i" * 64
    version_key = "v" * 64
    artifact_dir = tmp_path / "lv" / "artifacts" / version_key
    artifact_dir.mkdir(parents=True)
    evidence_path = artifact_dir / "evidence.txt"
    evidence_path.write_text("做空不是闹着玩的\n", encoding="utf-8")
    evidence_sha256 = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    (artifact_dir / "analysis_request.json").write_text(
        json.dumps({
            "event": "daily_analysis_input_required",
            "identity": identity,
            "version_key": version_key,
            "evidence_sha256": evidence_sha256,
            "evidence_path": str(evidence_path),
            "request_path": str(artifact_dir / "analysis_request.json"),
        }),
        encoding="utf-8",
    )

    class FakeService:
        @staticmethod
        def pending_items():
            return [{
                "identity": identity,
                "version_key": version_key,
                "name": "fixture.png",
                "author": "吕晓彤",
            }]

    handler = lambda progress: {"progress": progress}
    runtime = SimpleNamespace(
        args=SimpleNamespace(lv_output_dir=tmp_path / "lv"),
        _lv_service_for_sweep=lambda: FakeService(),
        lv_structured_input=handler,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_writer_failure_revision",
        lambda: "a" * 40,
    )

    progress, bound = (
        kol_daily_script._source_cli_structured_input_binding(
            runtime,
            "lv_text_image",
            identity,
        )
    )

    assert progress.status == "structured_input"
    assert progress.item_identity == identity
    assert progress.details["immutable_bindings"] == {
        "identity": identity,
        "version_key": version_key,
        "evidence_sha256": evidence_sha256,
    }
    assert bound is handler


def test_source_repair_validation_accepts_pending_resume():
    progress = SimpleNamespace(failure_fingerprint="a" * 64)
    convergence = SimpleNamespace(
        active_progress=lambda _adapter: None,
        pending_resume=lambda _adapter: (progress, {"event": "repair_closed"}),
        progress_for_fingerprint=lambda _adapter, _fingerprint: None,
    )
    service = SimpleNamespace(convergence=convergence)

    assert _source_repair_validation_progress(
        service,
        "subscription_video",
        "a" * 64,
    ) is progress


def test_source_repair_context_preserves_claim_state_for_download_repair():
    progress = WriterProgress.repair_required(
        item_identity="pdf-1",
        fingerprint=FailureFingerprint(
            adapter="lv_text_image",
            category="transport_error",
            code="detached_mid_command",
            stage="browser_eval",
            failure_revision="a" * 40,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="b" * 64,
        claim_receipt_summary={
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile="kol_lv_text_image_browser_eval",
        narrow_resume_surface="lv_text_image:pdf-1",
        retryability="retryable",
    )

    context = _source_repair_context(progress)

    assert context["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }


def test_blocked_legacy_transfer_can_reenter_exact_reconciliation():
    blocked = WriterProgress.user_action_required(
        item_identity="subscription_video:source",
        stage="source_run",
        action="manual save",
        blocker_identity="lv-cloud-transfer-not-materialized",
        dedup_key="lv-cloud-transfer-not-materialized",
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    )
    expected = WriterProgress.reconcile_required(
        item_identity="video-1",
        stage="cloud_transfer_reconciliation",
        effect_kind="cloud_transfer",
        claim_identity="lv_transfer:version-1:claim-2",
        readback_operation="read_lv_transfer_claim_receipt",
        claim_receipt_summary={
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 1,
        },
    )
    service = SimpleNamespace(
        status=lambda: {
            "last_sweep": {
                "source_states": [{
                    "name": "subscription_video",
                    "writer_progress": blocked.to_dict(),
                }],
            },
        },
    )
    runtime = SimpleNamespace(
        videos_blocked_reconciliation_progress=(
            lambda identity: expected
            if identity == "video-1"
            else pytest.fail("blocked identity changed")
        ),
    )

    assert kol_daily_script._source_effect_reconciliation_progress(
        service,
        "subscription_video",
        "video-1",
        runtime=runtime,
    ) == expected


def test_source_repair_validation_recovers_missing_convergence_observation():
    progress = WriterProgress.repair_required(
        item_identity="video-1",
        fingerprint=FailureFingerprint(
            adapter="subscription_video",
            category="internal_state_error",
            code="cloud_transfer_unobserved_reconciled_absent",
            stage="source_run",
            failure_revision="a" * 40,
            provider_contract_version="xiaocao_writer_v1",
        ),
        repair_revision=None,
        affected_set_digest="b" * 64,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile="kol_subscription_video_source_run",
        narrow_resume_surface="subscription_video:video-1",
        retryability="not_retryable",
    )
    recorded = []
    convergence = SimpleNamespace(
        active_progress=lambda _adapter: None,
        pending_resume=lambda _adapter: None,
        progress_for_fingerprint=lambda _adapter, _fingerprint: None,
        record=lambda candidate, *, slot: recorded.append((candidate, slot)),
    )
    service = SimpleNamespace(
        convergence=convergence,
        status=lambda: {
            "last_sweep": {
                "slot": "2026-08-11T07:00+08:00",
                "source_states": [{
                    "name": "subscription_video",
                    "writer_progress": progress.to_dict(),
                }],
            },
        },
    )

    recovered = _source_repair_validation_progress(
        service,
        "subscription_video",
        progress.failure_fingerprint,
    )

    assert recovered == progress
    assert recorded == [(progress, "2026-08-11T07:00+08:00")]


def test_lv_narrow_resume_supports_declared_source_surface():
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime._lv_service = object()
    runtime.args = SimpleNamespace(lv_output_dir=Path("/tmp/unused-lv"))
    runtime._lv_service_for_sweep = lambda: SimpleNamespace(
        pending_items=lambda: [],
    )
    calls = []
    runtime.lv = lambda **kwargs: calls.append(kwargs) or {"status": "no_update"}

    result = runtime.lv_narrow_resume("lv_text_image:source")
    nested_result = runtime.lv_narrow_resume("lv_text_image:lv_text_image:source")

    assert result == {"status": "no_update"}
    assert nested_result == {"status": "no_update"}
    assert calls == [{}, {}]


def test_lv_narrow_resume_skips_global_discovery_for_exact_identity():
    runtime = DailyRuntime.__new__(DailyRuntime)
    calls = []
    runtime.lv = lambda **kwargs: calls.append(kwargs) or {"status": "no_update"}

    result = runtime.lv_narrow_resume("lv_text_image:item-1")

    assert result == {"status": "no_update"}
    assert calls == [{"only_identity": "item-1", "refresh_listing": False}]


def test_lv_source_resume_uses_unique_persisted_bundle_without_listing(tmp_path):
    identity = "item-with-bundle"
    version_key = "version-with-bundle"
    artifact_dir = tmp_path / "lv" / "artifacts" / version_key
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "analysis_request.json").write_text(
        json.dumps({
            "identity": identity,
            "version_key": version_key,
        }),
        encoding="utf-8",
    )
    (artifact_dir / "validated_bundle.json").write_text(
        "{}\n",
        encoding="utf-8",
    )

    class FakeService:
        @staticmethod
        def pending_items():
            return [{
                "identity": identity,
                "version_key": version_key,
            }]

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(lv_output_dir=tmp_path / "lv")
    runtime._lv_service_for_sweep = lambda: FakeService()
    calls = []
    runtime.lv = lambda **kwargs: calls.append(kwargs) or {
        "status": "completed",
    }

    result = runtime.lv_narrow_resume("lv_text_image:source")

    assert result == {"status": "completed"}
    assert calls == [{
        "only_identity": identity,
        "refresh_listing": False,
    }]


def test_source_cli_narrow_runner_supports_xiaocao_wechat_live():
    calls: list[str] = []
    runtime = SimpleNamespace(
        lv_narrow_resume=lambda surface: {"lv": surface},
        videos_narrow_resume=lambda surface: {"video": surface},
        xiaocao_wechat_narrow_resume=lambda surface: (
            calls.append(surface) or {"status": "no_update"}
        ),
    )

    runner = _source_cli_narrow_runner(runtime, "xiaocao_wechat_live")

    assert runner("xiaocao_wechat_live:source") == {"status": "no_update"}
    assert runner("xiaocao_wechat_live:item-1") == {"status": "no_update"}
    assert calls == [
        "xiaocao_wechat_live:source",
        "xiaocao_wechat_live:item-1",
    ]


@pytest.mark.parametrize("surface", ["source", "kol-wechat-explicit"])
def test_source_cli_narrow_runner_supports_xiaocao_wechat_live_exact_repair(surface):
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(source_identity="kol-wechat-original")
    calls = []
    runtime.xiaocao_wechat = lambda **kwargs: calls.append(kwargs) or {"status": "waiting"}
    runtime.xiaocao_wechat_narrow_resume("xiaocao_wechat_live:" + surface)
    assert calls == [{"only_identity": "kol-wechat-original" if surface == "source" else surface}]


def test_runtime_initialization_defers_lianghui_config(monkeypatch, tmp_path):
    monkeypatch.setattr(
        kol_daily_script.LiangHuiMcpClient,
        "from_config",
        lambda *_args, **_kwargs: pytest.fail(
            "local source repair must not load LiangHui config"
        ),
    )

    runtime = DailyRuntime(
        SimpleNamespace(lianghui_config=None, output_dir=tmp_path)
    )

    assert runtime.args.output_dir == tmp_path


def test_household_context_retries_one_transient_read_failure():
    calls = 0
    pauses = []

    class Client:
        def load_context(self):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise DecisionError("亮灰 MCP request failed")
            return {"family_id": "family", "positions": []}

    assert _load_household_context_with_retry(Client(), pause=pauses.append) == {
        "family_id": "family",
        "positions": [],
    }
    assert calls == 2
    assert pauses == [1.0]


def test_household_context_source_validation_cli_uses_configured_read_only_probe(monkeypatch, tmp_path):
    observed = []
    progress = SimpleNamespace(failure_fingerprint="e" * 64)
    receipt = SimpleNamespace(to_dict=lambda: {"receipt_sha256": "f" * 64})
    monkeypatch.setattr(kol_daily_script, "_source_repair_validation_progress", lambda *args: progress)
    monkeypatch.setattr(kol_daily_script, "_source_repair_context", lambda p: {
        "exact": p.failure_fingerprint,
        "targeted_test_profile": "kol_lv_text_image_household_context",
    })
    target = {"source_identity": "a" * 64, "bundle_sha256": "b" * 64}
    monkeypatch.setattr(DailyRuntime, "lv_household_recovery_target", lambda self: target)
    monkeypatch.setattr(kol_daily_script, "_source_repair_slot", lambda service: "slot")
    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", lambda path: SimpleNamespace(
        convergence=SimpleNamespace(close_repair=lambda *args, **kwargs: {"closed": True})
    ))

    def configured_client(path):
        observed.append(path)
        return SimpleNamespace(load_context=lambda: {"family_id": "family", "positions": []})

    monkeypatch.setattr(kol_daily_script.LiangHuiMcpClient, "from_config", configured_client)

    class Validator:
        def __init__(self, root, *, ledger, provider_recovery_probe):
            self.probe = provider_recovery_probe

        def validate(self, context, *, repair_revision):
            assert context == {
                "exact": "e" * 64,
                "targeted_test_profile": "kol_lv_text_image_household_context",
                "provider_recovery_target": target,
            }
            assert self.probe() == {"family_id": "family", "positions": []}
            return receipt

    monkeypatch.setattr(kol_daily_script, "RepairValidationService", Validator)
    config = tmp_path / "private.toml"
    monkeypatch.setattr(sys, "argv", [
        "kol_daily.py", "validate-source-repair", "--source-adapter", "lv_text_image",
        "--failure-fingerprint", "e" * 64, "--lianghui-config", str(config),
        "--output-dir", str(tmp_path / "daily"), "--mailbox-output-dir", str(tmp_path / "mailbox"),
    ])
    assert kol_daily_script.main() == 0
    assert observed == [config]


def test_household_context_recovery_rejects_missing_or_ambiguous_bundle():
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime._lv_unique_persisted_bundle_identity = lambda: None
    runtime.lv = lambda **kwargs: pytest.fail("household recovery must not sweep")
    with pytest.raises(DailyError, match="unique retained"):
        runtime.lv_household_recovery_target()


def test_household_context_recovery_target_binds_canonical_retained_bundle(monkeypatch, tmp_path):
    identity, version = "a" * 64, "b" * 64
    base = tmp_path / "artifacts" / version
    base.mkdir(parents=True)
    bundle = base / "validated_bundle.json"
    bundle.write_text('{}\n')
    request = base / "analysis_request.json"
    request.write_text(json.dumps({"identity": identity, "version_key": version}))
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(lv_output_dir=tmp_path)
    runtime._lv_unique_persisted_bundle_identity = lambda: identity
    runtime._lv_service_for_sweep = lambda: SimpleNamespace(pending_items=lambda: [{"identity": identity, "version_key": version}])
    checked = []
    monkeypatch.setattr(kol_daily_script, "_require_canonical_semantic_artifact", lambda path, req: checked.append((path, req)) or path)
    assert runtime.lv_household_recovery_target() == {
        "source_identity": identity,
        "bundle_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
    }
    assert checked == [(bundle, {"analysis_request_path": str(request)})]


@pytest.mark.parametrize("changed", [False, True])
def test_household_context_resume_uses_receipt_bound_identity_without_source_sweep(changed):
    target = {"source_identity": "a" * 64, "bundle_sha256": "b" * 64}
    current = {**target, **({"bundle_sha256": "c" * 64} if changed else {})}
    calls = []
    runtime = SimpleNamespace(
        lv_household_recovery_target=lambda: current,
        lv_narrow_resume=lambda surface: calls.append(surface) or {"status": "no_update"},
    )
    if changed:
        with pytest.raises(DailyError, match="changed after validation"):
            kol_daily_script._resume_source_repair_outcome(
                runtime, "lv_text_image", "lv_text_image:source",
                failure_code="lianghui_mcp_request_failed", provider_recovery_target=target,
            )
        assert calls == []
    else:
        kol_daily_script._resume_source_repair_outcome(
            runtime, "lv_text_image", "lv_text_image:source",
            failure_code="lianghui_mcp_request_failed", provider_recovery_target=target,
        )
        assert calls == ["lv_text_image:" + target["source_identity"]]


def test_household_context_retries_two_transient_read_failures():
    calls = 0
    pauses = []

    class Client:
        def load_context(self):
            nonlocal calls
            calls += 1
            if calls <= 2:
                raise DecisionError("亮灰 MCP request failed")
            return {"family_id": "family", "positions": []}

    assert _load_household_context_with_retry(Client(), pause=pauses.append) == {
        "family_id": "family",
        "positions": [],
    }
    assert calls == 3
    assert pauses == [1.0, 3.0]


def test_household_context_stops_after_three_transient_read_failures():
    calls = 0
    pauses = []

    class Client:
        def load_context(self):
            nonlocal calls
            calls += 1
            raise DecisionError("亮灰 MCP request failed")

    with pytest.raises(DecisionError, match="MCP request failed"):
        _load_household_context_with_retry(Client(), pause=pauses.append)
    assert calls == 3
    assert pauses == [1.0, 3.0]


def test_household_context_does_not_retry_non_transient_failure():
    calls = 0
    pauses = []

    class Client:
        def load_context(self):
            nonlocal calls
            calls += 1
            raise DecisionError("亮灰 MCP omitted familyId or portfolio positions")

    with pytest.raises(DecisionError, match="omitted familyId"):
        _load_household_context_with_retry(Client(), pause=pauses.append)
    assert calls == 1
    assert pauses == []


def test_source_repair_resume_follows_bound_xiaocao_cloud_handoff(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        kol_daily_script,
        "_writer_failure_revision",
        lambda: "a" * 40,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_cloud_handoff_sleep",
        lambda _seconds: None,
    )

    runtime = SimpleNamespace(
        xiaocao_wechat_narrow_resume=lambda _surface: {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [{
                "identity": "kol-wechat-current",
                "capture_job_id": "kol-capture-current",
                "stage": "cloud_handoff",
                "status": "upload_claimed",
                "next_poll_not_before": "2026-08-10T16:12:43+08:00",
            }],
        },
        xiaocao_cloud_handoff=lambda identity, capture_job_id: (
            calls.append((identity, capture_job_id))
            or {
                "status": "no_update",
                "handoff_dispatched": True,
                "identity": identity,
                "capture_job_id": capture_job_id,
                "terminal_status": "completed",
                "handoff_id": "b" * 64,
                "mailbox_content_sha256": "f" * 64,
                "mailbox_outcome": "created",
            }
        ),
    )

    result = kol_daily_script._resume_source_repair_outcome(
        runtime,
        "xiaocao_wechat_live",
        "xiaocao_wechat_live:kol-wechat-current",
    )

    assert calls == [("kol-wechat-current", "kol-capture-current")]
    assert result["handoff_dispatched"] is True
    assert result["writer_progress"]["status"] == "terminal"


def test_filtered_image_repair_uses_read_only_preview_surface():
    calls = []
    runtime = SimpleNamespace(
        lv_narrow_resume=lambda _surface: pytest.fail(
            "filtered image repair must not use the normal replay surface"
        ),
        lv_filtered_image_reconcile=lambda surface: (
            calls.append(surface) or {"status": "no_update"}
        ),
    )

    result = kol_daily_script._resume_source_repair_outcome(
        runtime,
        "lv_text_image",
        "lv_text_image:item-1",
        failure_code="provider_download_filtered",
    )

    assert calls == ["lv_text_image:item-1"]
    assert result["writer_progress"]["status"] == "terminal"


def test_source_cli_narrow_runner_supports_subscription_video_absence_repair():
    progress = WriterProgress.reconcile_required(
        item_identity="video-1", stage="cloud_transfer_reconciliation",
        effect_kind="cloud_transfer", claim_identity="lv_transfer:version-1:claim-1",
        readback_operation="read_lv_transfer_claim_receipt",
        claim_receipt_summary={"claim_count": 1, "receipt_count": 0,
                               "uncertain_effect_count": 1},
    )
    blocked = WriterProgress.user_action_required(
        item_identity="video-1", stage="cloud_transfer_confirmation",
        action="等待可核验转存结果", blocker_identity="lv-cloud-transfer-not-materialized",
        dedup_key="lv-cloud-transfer-not-materialized:video-1",
        claim_receipt_summary={"claim_count": 1, "receipt_count": 0,
                               "uncertain_effect_count": 1},
    )
    calls = []
    runtime = SimpleNamespace(
        videos_narrow_resume=lambda _surface: pytest.fail("absence repair must not retry acquisition"),
        videos_blocked_reconciliation_progress=lambda identity: (
            calls.append(identity) or progress
        ),
        videos_reconcile=lambda bound: kol_daily_script._reconciliation_result(
            bound, {"status": "waiting", "writer_progress": blocked.to_dict()},
        ),
    )
    result = kol_daily_script._resume_source_repair_outcome(
        runtime, "subscription_video", "subscription_video:video-1",
        failure_code="cloud_transfer_unobserved_reconciled_absent",
    )
    assert calls == ["video-1"]
    assert result["writer_progress"] == blocked.to_dict()


def test_rollout_verification_uses_local_git_config_and_state(
    tmp_path,
    monkeypatch,
):
    revision = "a" * 40
    root = Path(kol_daily_script.__file__).resolve().parents[1]
    config = tmp_path / "xiaocao.yaml"
    config.write_text("paper_only: true\n", encoding="utf-8")
    config.chmod(0o600)
    output = tmp_path / "daily"
    output.mkdir()
    (output / "events.jsonl").write_text("{}\n", encoding="utf-8")
    args = SimpleNamespace(config=config, output_dir=output)
    readback = RolloutReadback(
        automation_id="automation-1",
        writer_task_id="task-1",
        target_revision=revision,
        active_writer_count=1,
        duplicate_automation_count=0,
        automation_owner="automation-1",
        automation_readback=True,
        worktree_protected=True,
        dependencies_ready=True,
        private_config_ready=True,
        restored_state_ready=True,
    )
    unsigned = {
        "schema_version": 1,
        "automation_id": "automation-1",
        "writer_task_id": "task-1",
        "active_writer_task_ids": ["task-1"],
        "duplicate_automation_ids": [],
        "automation_owner": "automation-1",
        "cwd": str(root),
        "target_revision": revision,
        "observed_at": "2026-08-09T10:05:00+08:00",
        "enabled": True,
        "schedule": "RRULE:FREQ=HOURLY;BYMINUTE=0",
        "prompt_sha256": "b" * 64,
    }
    evidence = {
        **unsigned,
        "receipt_sha256": hashlib.sha256(
            json.dumps(
                unsigned,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
    }
    monkeypatch.setattr(
        kol_daily_script,
        "resolve_repository_revision",
        lambda _root: revision,
    )

    def git(command, **_kwargs):
        if command[:3] == ("git", "rev-parse", "--verify"):
            return CompletedProcess(command, 0, f"{revision}\n", "")
        if command[:2] == ("git", "status"):
            return CompletedProcess(
                command,
                0,
                "?? .scratch/kol-writer-self-repair/spec.md\n",
                "",
            )
        raise AssertionError(command)

    monkeypatch.setattr(kol_daily_script.subprocess, "run", git)
    _verify_rollout_evidence(readback, evidence, args=args)


def test_agent_json_disables_canonical_tty_for_long_response(
    monkeypatch,
) -> None:
    response = {"message": {"payload": "x" * 5000}}

    class FakeTty(io.StringIO):
        def isatty(self) -> bool:
            return True

        def fileno(self) -> int:
            return 42

    original = [0, 0, 0, termios.ICANON | termios.ECHO, 0, 0, [0] * 32]
    applied: list[list] = []
    monkeypatch.setattr(sys, "stdin", FakeTty(json.dumps(response) + "\n"))
    monkeypatch.setattr(
        termios,
        "tcgetattr",
        lambda descriptor: [*original[:6], list(original[6])],
    )
    monkeypatch.setattr(
        termios,
        "tcsetattr",
        lambda descriptor, when, attributes: applied.append(attributes),
    )

    assert _read_agent_json({"event": "test_input_required"}) == response
    assert applied[0][3] & (termios.ICANON | termios.ECHO) == 0
    assert applied[0][6][termios.VMIN] == 1
    assert applied[0][6][termios.VTIME] == 0
    assert applied[1] == original


def test_xiaocao_wait_resume_restores_network_guardian_on_failure(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import xiaocao.kol.human_playback as human_playback

    events = []
    @contextmanager
    def owner(path):
        events.append(('acquired', path))
        try:
            yield
        finally:
            events.append(('restored', path))
    class Coordinator:
        def __init__(self, path): self.path = path
        def resume_wait(self, source, *, item_identity):
            assert events[-1][0] == 'acquired'
            assert source['name'] == 'xiaocao_wechat_live'
            assert item_identity == 'original-item'
            raise RuntimeError('provider failed')
    monkeypatch.setattr(human_playback,'human_capture_network_owner',owner)
    monkeypatch.setattr(kol_daily_script,'DailyCoordinator',Coordinator)
    args = SimpleNamespace(source_adapter='xiaocao_wechat_live',source_identity='original-item',
        output_dir=tmp_path/'daily',xiaocao_wechat_output_dir=tmp_path/'subscription')
    with pytest.raises(RuntimeError,match='provider failed'):
        kol_daily_script._resume_source_wait(object(),args)
    assert events == [('acquired',tmp_path/'native_share_bridge.json'),
                      ('restored',tmp_path/'native_share_bridge.json')]


def test_other_source_wait_resume_does_not_acquire_xiaocao_guardian(tmp_path, monkeypatch):
    import xiaocao.kol.human_playback as human_playback
    monkeypatch.setattr(human_playback,'human_capture_network_owner',lambda _:pytest.fail('unexpected capture guardian'))
    class Coordinator:
        def __init__(self, path): pass
        def resume_wait(self, source, *, item_identity):
            return {'source':source['name'],'identity':item_identity}
    monkeypatch.setattr(kol_daily_script,'DailyCoordinator',Coordinator)
    args = SimpleNamespace(source_adapter='wechat_official_accounts',source_identity='article',
        output_dir=tmp_path/'daily',xiaocao_wechat_output_dir=tmp_path/'subscription')
    assert kol_daily_script._resume_source_wait(object(),args) == {'source':'wechat_official_accounts','identity':'article'}


@pytest.mark.parametrize("invalid", [None, "operation", "hash", "identity"])
def test_mailbox_connector_send_envelope_preserves_receipt_binding(
    tmp_path, monkeypatch, invalid,
):
    from xiaocao.kol.mailbox import MailboxError

    replies = []
    requests = []

    def reply(request):
        requests.append(request)
        arguments = request["arguments"]
        value = {"outcome": "created", "receipt": {
            "operation": "send_mailbox_message",
            "family_id": "family-one", "mailbox_id": "kol.handoff",
            "message_id": arguments["message_id"],
            "message_type": "xiaocao.kol_handoff", "schema_version": 1,
            "content_sha256": arguments["content_sha256"],
            "created_by": "user-one", "created_at": "2026-10-27T00:00:00.000Z",
        }}
        if invalid == "operation":
            value["operation"] = "ack_mailbox_message"
        elif invalid == "hash":
            value["receipt"]["content_sha256"] = "f" * 64
        elif invalid == "identity":
            value["receipt"]["message_id"] = "f" * 64
        replies.append(value)
        return json.dumps(value) + "\n"

    monkeypatch.setattr(kol_daily_script, "_read_agent_line", reply)
    runtime = DailyRuntime(SimpleNamespace(mailbox_output_dir=tmp_path, output_dir=tmp_path))
    capsule = {"schema_version": 2, "handoff_id": "a" * 64,
               "handoff_sha256": "b" * 64, "content_transport": "public_url_only",
               "large_payload_local_bytes": 0}

    def publish():
        return runtime.publish_mailbox_handoff(capsule, object_kind="article", title="测试交接")

    if invalid:
        with pytest.raises(MailboxError, match="authoritative receipt"):
            publish()
    else:
        result = publish()
        assert result["mailbox_outcome"] == "created"
        assert result["content_sha256"] == replies[0]["receipt"]["content_sha256"]
    assert len(requests) == 1
    assert "operation" not in replies[0] or invalid == "operation"


@pytest.mark.parametrize("partial", [b"", b'{"activated":'])
def test_native_input_timeout_bounds_missing_and_partial_reply(partial):
    read_fd, write_fd = os.pipe()
    try:
        if partial:
            os.write(write_fd, partial)
        with pytest.raises(EnrichmentDiagnosticError):
            kol_daily_script._read_native_agent_line(read_fd, timeout=0.02)
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_native_input_timeout_is_classified_without_losing_deadline():
    read_fd, write_fd = os.pipe()
    try:
        run = _classified_source(
            "xiaocao_wechat_live",
            lambda: kol_daily_script._read_native_agent_line(read_fd, timeout=0.02),
        )
        result = run()
        assert result["status"] == "waiting"
        assert result["failure"] == {
            "category": "input_error",
            "code": "native_playback_input_timeout",
            "stage": "native_playback_input",
            "retryable": True,
        }
        assert result["waiting_items"] == []
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_native_input_reads_long_utf8_reply_without_truncation():
    read_fd, write_fd = os.pipe()
    raw = json.dumps({"title": "原任务" * 1500}, ensure_ascii=False) + "\n"
    import threading
    writer = threading.Thread(target=lambda: os.write(write_fd, raw.encode()))
    writer.start()
    try:
        assert kol_daily_script._read_native_agent_line(read_fd, timeout=2) == raw
    finally:
        writer.join(timeout=2)
        os.close(read_fd)
        os.close(write_fd)


def test_native_input_timeout_restores_tty(monkeypatch):
    class FakeTty(io.StringIO):
        def isatty(self):
            return True

        def fileno(self):
            return 42

    original = [0, 0, 0, termios.ICANON | termios.ECHO, 0, 0, [0] * 32]
    applied = []
    monkeypatch.setattr(sys, "stdin", FakeTty())
    monkeypatch.setattr(termios, "tcgetattr", lambda _: original)
    monkeypatch.setattr(termios, "tcsetattr", lambda _, when, attrs: applied.append(attrs))
    def timeout(*args, **kwargs):
        raise DailyError("native playback input timed out")
    monkeypatch.setattr(kol_daily_script, "_read_native_agent_line", timeout)
    with pytest.raises(DailyError):
        kol_daily_script._read_agent_line({"action": "activate_xiaoetong_mini_program"})
    assert applied[-1] == original


@pytest.mark.parametrize("action,seconds", [
    ("activate_xiaoetong_mini_program", 1200),
    ("resolve_xiaoetong_page", 1200),
    ("initialize_liuguan_native_replay", 180),
])
def test_native_input_timeout_advertises_same_deadline_before_output(
    monkeypatch, action, seconds,
):
    request = {"action": action, "subscription_id": "original"}
    ticks = [100.0]
    emitted = []
    class Input(io.StringIO):
        def fileno(self):
            return 42
    monkeypatch.setattr(sys, "stdin", Input())
    monkeypatch.setattr(kol_daily_script, "monotonic", lambda: ticks[0])
    def slow_output(raw, **kwargs):
        emitted.append(json.loads(raw))
        ticks[0] += seconds + 1
    monkeypatch.setattr("builtins.print", slow_output)
    before = datetime.now(timezone.utc)
    # Output/dispatch delay must consume the original budget, not renew it.
    with pytest.raises(EnrichmentDiagnosticError):
        kol_daily_script._read_agent_line(request)
    after = datetime.now(timezone.utc)
    assert emitted[0]["input_timeout_seconds"] == seconds
    advertised = datetime.fromisoformat(emitted[0]["input_deadline_at"])
    assert before <= advertised - timedelta(seconds=seconds) <= after
    assert request == {"action": action, "subscription_id": "original"}


def _canonical_sha256(value: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


@pytest.mark.parametrize(
    "handoff_parts",
    [
        ("wechat_subscription", "items", "kol-wechat-current", "handoffs"),
        ("imported_handoffs",),
    ],
)
def test_xiaocao_runtime_imports_portable_handoff_before_status(
    tmp_path,
    monkeypatch,
    handoff_parts,
):
    handoff_dir = tmp_path / "xiaocao"
    for part in handoff_parts:
        handoff_dir /= part
    handoff_dir.mkdir(parents=True)
    media_sha256 = "a" * 64
    handoff_id = "b" * 64
    job_id = f"kol-netdisk-{media_sha256[:16]}"
    snapshot = {
        "schema_version": 1,
        "status": "video_ready",
        "provider": "baidu_consumer_page",
        "job_id": job_id,
        "netdisk_directory": "/课程/自己的课/小草",
        "netdisk_path": "/课程/自己的课/小草/target-compressed.mp4",
        "video_basename": "target-compressed.mp4",
        "video_sha256": media_sha256,
        "video_sha256_kind": "content_sha256",
        "video_size_bytes": 123456,
        "video_duration_seconds": 1800.5,
        "source_mode": "cloud_handoff",
        "large_payload_local_bytes": 0,
        "handoff_id": handoff_id,
    }
    capsule = {
        "schema_version": 2,
        "source": "xiaocao",
        "author": "小草",
        "handoff_id": handoff_id,
        "capture_job_id": "kol-capture-test",
        "live_id": "live-test",
        "captured_at": "2026-08-01T19:30:00+08:00",
        "media_basename": "target-compressed.mp4",
        "media_sha256": media_sha256,
        "media_size_bytes": 123456,
        "media_duration_seconds": 1800.5,
        "netdisk_job_id": job_id,
        "cloud_reference": "baidu:/课程/自己的课/小草/target-compressed.mp4",
        "provider": "baidu_consumer_page",
        "large_payload_local_bytes": 0,
        "published_at": "2026-08-01T19:45:00+08:00",
        "netdisk_job_snapshot": snapshot,
        "netdisk_job_snapshot_sha256": _canonical_sha256(snapshot),
    }
    capsule["handoff_sha256"] = _canonical_sha256(capsule)
    (handoff_dir / "kol-capture-test.json").write_text(
        json.dumps(capsule, ensure_ascii=False),
        encoding="utf-8",
    )
    calls: list[str] = []

    class FakeNetdisk:
        def status(self, requested_job_id):
            assert requested_job_id == job_id
            assert calls == ["import"]
            return {"status": "decided", "job_id": job_id}

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

        def import_handoff_capsule(self, value):
            assert value == capsule
            calls.append("import")
            return {"status": "video_ready", "job_id": job_id}

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=tmp_path / "xiaocao",
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )

    assert runtime.xiaocao() == {"status": "no_update"}
    assert calls == ["import"]


def test_xiaocao_runtime_upgrades_only_latest_decided_publication(tmp_path, monkeypatch):
    xiaocao_output = tmp_path / "xiaocao"
    handoff_dir = xiaocao_output / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    job_id = "kol-netdisk-current"
    handoff = {
        "schema_version": 1,
        "handoff_id": "a" * 64,
        "capture_job_id": "kol-current",
        "netdisk_job_id": job_id,
        "published_at": "2026-08-06T16:00:00+08:00",
        "source_published_at": "2026-07-23T08:44:00+08:00",
        "source_event_date": "2026-07-23",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-current.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"items": []}', encoding="utf-8")
    prior_result = tmp_path / "prior-result.json"
    prior_result.write_text(
        '{"status": "completed", "items": [{}]}',
        encoding="utf-8",
    )
    upgraded_result = tmp_path / "upgraded-result.json"
    upgraded_result.write_text(
        json.dumps({
            "status": "completed",
            "items": [{
                "daily_terminal": {
                    "kind": "source_event",
                    "gray_report": {"status": "published"},
                },
            }],
        }),
        encoding="utf-8",
    )
    calls: list[dict[str, object]] = []

    class FakeNetdisk:
        def status(self, requested_job_id):
            assert requested_job_id == job_id
            return {
                "status": "decided",
                "decision_result_path": str(prior_result),
                "decision_bundle_path": str(bundle),
                "decision_bundle_sha256": hashlib.sha256(
                    bundle.read_bytes()
                ).hexdigest(),
                "transcript_sha256": "b" * 64,
            }

        def decide(self, requested_job_id, **kwargs):
            assert requested_job_id == job_id
            calls.append(kwargs)
            return {"decision_result_path": str(upgraded_result)}

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=xiaocao_output,
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )
    pipeline = object()
    contexts = []
    runtime._pipeline = lambda context: contexts.append(context) or pipeline

    result = runtime.xiaocao()

    assert result["status"] == "completed"
    assert result["events"][0]["gray_report"]["status"] == "published"
    assert len(calls) == 1
    assert calls[0]["pipeline"] is pipeline
    assert calls[0]["reconcile_daily_terminal"] is True
    assert contexts[0].source_published_at == "2026-07-23T08:44:00+08:00"


def test_xiaocao_completed_handoff_requires_hash_bound_terminal(
    tmp_path,
    monkeypatch,
):
    xiaocao_output = tmp_path / "xiaocao"
    handoff_dir = xiaocao_output / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff = {
        "schema_version": 1,
        "handoff_id": "a" * 64,
        "capture_job_id": "kol-current",
        "netdisk_job_id": "kol-netdisk-current",
        "published_at": "2026-08-06T16:00:00+08:00",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-current.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )
    result_path = tmp_path / "decision-result.json"
    result_path.write_text(
        json.dumps({"items": [{"daily_terminal": {"kind": "source_event"}}]}),
        encoding="utf-8",
    )

    class FakeNetdisk:
        @staticmethod
        def status(_job_id):
            return {
                "status": "decided",
                "decision_result_path": str(result_path),
                "decision_result_sha256": "b" * 64,
            }

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=xiaocao_output,
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )

    with pytest.raises(DailyError, match="decision result changed"):
        runtime.xiaocao()


def test_xiaocao_completed_mailbox_reads_terminal_without_replaying_effects(
    tmp_path, monkeypatch,
):
    xiaocao_output = tmp_path / "xiaocao"
    handoff_dir = xiaocao_output / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff_id = "a" * 64
    handoff = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "capture_job_id": "kol-current",
        "netdisk_job_id": "kol-netdisk-current",
        "published_at": "2026-08-06T16:00:00+08:00",
        "large_payload_local_bytes": 0,
        "source_mode": "cloud_handoff",
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-current.json").write_text(json.dumps(handoff))
    terminal = {
        "kind": "source_event",
        "event_id": "kol-current",
        "content_value": {
            "status": "promoted", "tier": "alert_eligible",
            "reason": "有当前决策价值。",
        },
        "gray_report": {
            "status": "published", "receipt": "gray-receipt",
            "detail_url": "https://reader.example/report-1", "terminal_order": 1,
        },
        "alert": {
            "status": "delivered", "receipt": "alert-receipt",
            "all_recipients": True, "stable_link_count": 1,
            "stable_report_url": "https://reader.example/report-1",
            "terminal_order": 3,
        },
        "book_kol_us": {
            "book": "KOL-US", "paper_only": True, "status": "no_trade",
            "reason": "没有可验证的美股入场条件。", "terminal_order": 2,
        },
        "knowledge_effect": {"status": "reusable_knowledge"},
    }
    result_path = tmp_path / "decision-result.json"
    result_path.write_text(json.dumps({"items": [{"daily_terminal": terminal}]}))

    class FakeNetdisk:
        @staticmethod
        def status(job_id):
            assert job_id == "kol-netdisk-current"
            return {
                "status": "decided",
                "decision_result_path": str(result_path),
                "decision_result_sha256": hashlib.sha256(
                    result_path.read_bytes()
                ).hexdigest(),
            }

        @staticmethod
        def decide(*args, **kwargs):
            pytest.fail("completed mailbox must not repeat business effects")

    class FakeService:
        def __init__(self, *args, **kwargs):
            self.netdisk = FakeNetdisk()

        @staticmethod
        def import_handoff_capsule(capsule):
            assert capsule == handoff

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=xiaocao_output,
        decision_output_dir=tmp_path / "decisions",
    )

    result = runtime._process_mailbox_message({
        "message_id": handoff_id,
        "payload": handoff,
    })

    assert result["business_complete"] is True
    assert result["events"] == [terminal]
    progress = result["writer_progress"]
    assert progress["status"] == "terminal"
    assert progress["gray_report_terminal"] == "published"
    assert progress["reminder_terminal"] == "delivered"
    assert progress["book_terminal"] == "no_trade"
    assert progress["knowledge_terminal"] == "reusable_knowledge"
    assert progress["claim_receipt_summary"] == {
        "claim_count": 2, "receipt_count": 2, "uncertain_effect_count": 0,
    }


def test_daily_runtime_runs_xiaocao_wechat_subscription(tmp_path, monkeypatch):
    calls: list[tuple[str, object]] = []
    sessions = []

    class FakeHistoryReader:
        def __init__(self, contact, *, executable, limit):
            calls.append(("reader", (contact, executable, limit)))

        def __call__(self):
            return {"messages": []}

    class FakeCaptureDriver:
        def __init__(self, output_dir, *, decision_output):
            calls.append(("capture", (output_dir, decision_output)))

    class FakeSubscription:
        def __init__(
            self,
            output_dir,
            *,
            history_reader,
            browser_exchange,
            handoff_exchange,
            before_handoff,
            capture_driver,
            contact,
            password,
            playback_route,
            human_entry_session_id,
        ):
            sessions.append(human_entry_session_id)
            assert callable(history_reader)
            assert callable(browser_exchange)
            assert callable(handoff_exchange)
            assert callable(before_handoff)
            assert isinstance(capture_driver, FakeCaptureDriver)
            calls.append(
                (
                    "subscription",
                    (output_dir, contact, password, playback_route),
                )
            )

        def run_once(self, *, opencli_session, opencli_profile=None):
            calls.append(("run", (opencli_session, opencli_profile)))
            return {"status": "no_update"}

    monkeypatch.setattr(
        kol_daily_script, "WechatCliHistoryReader", FakeHistoryReader
    )
    monkeypatch.setattr(
        kol_daily_script, "XiaocaoLiveCaptureDriver", FakeCaptureDriver
    )
    monkeypatch.setattr(
        kol_daily_script, "XiaocaoWechatLiveSubscription", FakeSubscription
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_wechat_output_dir=tmp_path / "wechat",
        xiaocao_wechat_contact="福利官小花四-刘丹",
        xiaocao_live_password="666",
        wechat_cli=tmp_path / "wechat-cli",
        wechat_history_limit=80,
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )

    assert runtime.xiaocao_wechat() == {"status": "no_update"}
    assert calls == [
        (
            "reader",
            (
                "福利官小花四-刘丹",
                tmp_path / "wechat-cli",
                80,
            ),
        ),
        ("capture", (tmp_path / "wechat", tmp_path / "decisions")),
        (
            "subscription",
            (
                tmp_path / "wechat",
                "福利官小花四-刘丹",
                "666",
                "wechat_mini_program",
            ),
        ),
        ("run", ("xiaocao-lv-subscription", None)),
    ]

    assert runtime.xiaocao_wechat() == {"status": "no_update"}
    assert len(sessions) == 2 and sessions[0] == sessions[1]


def test_source_cli_narrow_runner_supports_xiaocao_wechat_live_in_local_capture(
    tmp_path, monkeypatch,
):
    calls = []

    class FakeCoordinator:
        def __init__(self, _output_dir):
            pass

        def run(self, sources, *, blocker_sender, allow_early_start=False, automation_slot_start=None, automation_acquired_at=None):
            source = sources[0]
            result = source["narrow_resume"](
                "xiaocao_wechat_live:kol-wechat-recovered"
            )
            assert result["already_completed"] is True
            assert result["identity"] == "kol-wechat-recovered"
            assert result["writer_progress"]["status"] == "terminal"
            return {"status": "completed", "silent": True}

    def capture(self, *, only_identity=None):
        assert only_identity == "kol-wechat-recovered", "must not scan another item"
        calls.append(only_identity)
        return {"status": "no_update", "already_completed": True,
                "identity": only_identity}

    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    monkeypatch.setattr(DailyRuntime, "reconcile_local_mailbox", lambda self: [])
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "capture-local",
                                    "--output-dir", str(tmp_path / "daily")])
    assert kol_daily_script.main() == 0
    assert calls == ["kol-wechat-recovered"]


def test_capture_local_cli_runs_live_and_official_account_sources(
    tmp_path,
    monkeypatch,
):
    observed: dict[str, object] = {}

    class FakeCoordinator:
        def __init__(self, output_dir):
            observed["output_dir"] = output_dir

        def run(self, sources, *, blocker_sender, allow_early_start=False, automation_slot_start=None, automation_acquired_at=None):
            observed["source_names"] = [source["name"] for source in sources]
            observed["priorities"] = [source["priority"] for source in sources]
            observed["results"] = [source["run"]() for source in sources]
            assert callable(blocker_sender)
            return {"status": "completed", "silent": True}

    def capture(self):
        assert not hasattr(self, "client")
        return {"status": "no_update"}

    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    monkeypatch.setattr(DailyRuntime, "wechat_official_local", capture)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "capture-local",
            "--output-dir",
            str(tmp_path / "daily"),
            "--mailbox-output-dir",
            str(tmp_path / "mailbox"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed == {
        "output_dir": tmp_path / "daily",
        "source_names": [
            "xiaocao_wechat_live",
            "wechat_official_accounts",
        ],
        "priorities": [10, 20],
        "results": [
            {"status": "no_update"},
            {"status": "no_update"},
        ],
    }


@pytest.mark.parametrize("backfill_since", [None, "2026-09-23"])
def test_capture_xiaocao_item_cli_runs_only_the_bound_manifest_identity(
    tmp_path,
    monkeypatch,
    backfill_since,
):
    observed: dict[str, object] = {}

    def capture(self, *, only_identity=None):
        observed["has_client"] = hasattr(self, "_client")
        observed["identity"] = only_identity
        observed["backfill_since"] = self.args.xiaocao_backfill_since
        return {"status": "no_update", "identity": only_identity}

    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    monkeypatch.setattr(
        kol_daily_script,
        "_follow_cloud_handoff",
        lambda runtime, result: None,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "capture-xiaocao-item",
            "--source-identity",
            "kol-wechat-current",
            "--output-dir",
            str(tmp_path / "daily"),
        ] + (["--xiaocao-backfill-since", backfill_since] if backfill_since else []),
    )

    assert kol_daily_script.main() == 0
    assert observed == {
        "has_client": False,
        "identity": "kol-wechat-current",
        "backfill_since": backfill_since,
    }


def test_manual_backfill_flag_cannot_widen_scheduled_capture(monkeypatch):
    monkeypatch.setattr(sys, "argv", [
        "kol_daily.py", "capture-local", "--xiaocao-backfill-since", "2026-09-23",
        "--source-identity", "kol-wechat-current",
    ])
    with pytest.raises(SystemExit) as error:
        kol_daily_script.main()
    assert error.value.code == 2


def test_capture_exact_catalogue_fault_returns_repair_and_nonzero(tmp_path, monkeypatch, capsys):
    identity = "kol-wechat-" + "a"*24
    def capture(self, **kwargs):
        error = EnrichmentDiagnosticError(
            "safe catalogue fault", category="provider_contract_error",
            code="original_catalog_binding_invalid", stage="recorded_catalog",
        )
        error.waiting_items = [{"identity":identity, "capture_job_id":"original-capture"}]
        raise error
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    monkeypatch.setattr(kol_daily_script, "_follow_cloud_handoff", lambda *a, **kw: None)
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "capture-xiaocao-item",
        "--source-identity", identity, "--output-dir", str(tmp_path/"daily")])
    assert kol_daily_script.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "action_required"
    assert result["writer_progress"]["item_identity"] == identity
    assert result["writer_progress"]["status"] == "repair_required"
    assert result["required_actions"][0]["owner"] == "agent"
    assert result["required_actions"][0]["repair_instruction"]
    assert result["failure"]["code"] == "original_catalog_binding_invalid"
    service = DailyCoordinator(tmp_path/"daily")
    fingerprint = result["writer_progress"]["failure_fingerprint"]
    progress = kol_daily_script._source_repair_validation_progress(
        service, "xiaocao_wechat_live", fingerprint)
    assert progress.item_identity == identity
    assert service._repair_originating_sweep(service.events(),
        source="xiaocao_wechat_live", progress=progress) is not None


def test_capture_exact_raw_catalogue_fault_is_bound_to_original(tmp_path, monkeypatch, capsys):
    from xiaocao.kol.replay_catalog import ReplayCatalogError
    identity = "kol-wechat-" + "a"*24
    def capture(self, **kwargs):
        raise ReplayCatalogError("catalog_configuration_invalid")
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    monkeypatch.setattr(kol_daily_script, "_follow_cloud_handoff", lambda *a, **kw: None)
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "capture-xiaocao-item",
        "--source-identity", identity, "--output-dir", str(tmp_path/"daily")])
    assert kol_daily_script.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result["writer_progress"]["item_identity"] == identity
    assert result["required_actions"][0]["stage"] == "recorded_catalog"


def test_capture_exact_login_notifies_once_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    identity = "kol-wechat-" + "a"*24
    notices = []
    def capture(self, **kwargs):
        error = EnrichmentDiagnosticError(
            "login needed", category="authentication_error",
            code="recorded_course_account_login_required",
            stage="recorded_course_authorization",
        )
        error.waiting_items = [{"identity":identity, "capture_job_id":"original-capture"}]
        raise error
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    monkeypatch.setattr(kol_daily_script, "_sender", lambda *args: notices.append(args))
    monkeypatch.setattr(kol_daily_script, "_follow_cloud_handoff", lambda *a, **kw: None)
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "capture-xiaocao-item",
        "--source-identity", identity, "--output-dir", str(tmp_path/"daily")])
    for _ in range(2):
        assert kol_daily_script.main() == 2
        result = json.loads(capsys.readouterr().out)
        assert result["required_actions"][0]["owner"] == "user"
        assert "Edge" in result["required_actions"][0]["action"]
    assert len(notices) == 1
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat",
        lambda self, **kwargs: {"status":"no_update", "identity":identity})
    assert kol_daily_script.main() == 0
    capsys.readouterr()
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    assert kol_daily_script.main() == 2
    capsys.readouterr()
    assert len(notices) == 1
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat",
        lambda self, **kwargs: {"status":"no_update", "identity":identity,
                               "already_completed":True})
    assert kol_daily_script.main() == 0
    capsys.readouterr()
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    assert kol_daily_script.main() == 2
    capsys.readouterr()
    assert len(notices) == 2


def test_capture_exact_corrupt_claim_preserves_uncertainty_and_original(tmp_path, monkeypatch, capsys):
    identity = "kol-wechat-" + "a"*24
    def capture(self, **kwargs):
        raise json.JSONDecodeError("private body", "secret", 0)
    monkeypatch.setattr(DailyRuntime, "xiaocao_wechat", capture)
    monkeypatch.setattr(kol_daily_script, "_follow_cloud_handoff", lambda *a, **kw: None)
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "capture-xiaocao-item",
        "--source-identity", identity, "--output-dir", str(tmp_path/"daily")])
    assert kol_daily_script.main() == 2
    output = capsys.readouterr().out
    assert "secret" not in output and "private body" not in output
    progress = json.loads(output)["writer_progress"]
    assert progress["item_identity"] == identity
    assert progress["failure"]["code"] == "unhandled_source_exception"
    assert progress["claim_receipt_summary"]["uncertain_effect_count"] == 1


def test_capture_exact_repairs_keep_independent_targets_and_reject_shared_fingerprint(tmp_path):
    from xiaocao.kol.writer_progress import ProgressContractError
    service = DailyCoordinator(tmp_path/"daily")
    identities = ["kol-wechat-" + letter*24 for letter in ("a", "b")]
    results = []
    for identity in identities:
        error = EnrichmentDiagnosticError("safe", category="provider_contract_error",
            code="catalog_configuration_invalid", stage="recorded_catalog")
        error.waiting_items = [{"identity":identity, "stage":"recorded_catalog"}]
        result = kol_daily_script._classified_narrow_source(
            "xiaocao_wechat_live", lambda _surface: (_ for _ in ()).throw(error),
        )(f"xiaocao_wechat_live:{identity}")
        service.record_exact_capture_progress("xiaocao_wechat_live", result)
        results.append(result)
    fingerprints = [r["writer_progress"]["failure_fingerprint"] for r in results]
    assert fingerprints[0] == fingerprints[1]
    observed = [row["progress"]["item_identity"] for row in service.convergence.events()
                if row["event"] == "failure_observed"]
    assert observed == identities
    with pytest.raises(ProgressContractError, match="multiple original targets"):
        kol_daily_script._source_repair_validation_progress(
            service, "xiaocao_wechat_live", fingerprints[0])


def test_local_capture_retained_repair_cannot_exit_as_quiet_success():
    result = {"status":"completed", "silent":True, "health":"degraded"}
    output, status = kol_daily_script._local_capture_outcome(result)
    assert status == 2
    assert output["silent"] is False
    assert output["status"] == "action_required"


def test_remote_run_drains_mailbox_before_existing_sources(
    tmp_path,
    monkeypatch,
):
    observed: dict[str, object] = {}

    class FakeCoordinator:
        def __init__(self, output_dir):
            observed["output_dir"] = output_dir

        def _beijing_now(self):
            return datetime.fromisoformat("2026-11-01T10:57:30+08:00")

        def run(self, sources, *, blocker_sender, allow_early_start=False, automation_slot_start=None, automation_acquired_at=None):
            observed["order"].append("coordinator")
            observed["slot"] = automation_slot_start
            observed["acquired_at"] = automation_acquired_at
            observed["source_names"] = [source["name"] for source in sources]
            observed["priorities"] = [source["priority"] for source in sources]
            observed["results"] = [source["run"]() for source in sources]
            assert callable(blocker_sender)
            return {"status": "completed", "silent": True}

        def events(self):
            return []

    class FakeRuntime:
        def __init__(self, args):
            self.args = args

        def mailbox(self):
            observed["order"] = ["mailbox"]
            return {
                "status": "waiting",
                "attempted_message_ids": ["a" * 64],
            }

        @staticmethod
        def lv():
            return {"status": "no_update"}

        @staticmethod
        def videos():
            return {"status": "no_update"}

        @staticmethod
        def wechat_official(*, exclude_handoff_ids=()):
            observed["official_exclusions"] = tuple(exclude_handoff_ids)
            return {"status": "no_update"}

        @staticmethod
        def xiaocao(*, exclude_handoff_ids=()):
            observed["xiaocao_exclusions"] = tuple(exclude_handoff_ids)
            return {"status": "no_update"}

        @staticmethod
        def viewpoints():
            return {"status": "no_update"}

    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setenv("XIAOCAO_AUTOMATION_HOUR_START_AT", "2026-11-01T11:00:00+08:00")
    monkeypatch.setenv("XIAOCAO_AUTOMATION_ACQUIRED_AT", "2026-11-01T10:57:19+08:00")
    monkeypatch.setattr(
        sys,
        "argv",
        ["kol_daily.py", "run", "--output-dir", str(tmp_path / "daily")],
    )

    assert kol_daily_script.main() == 0
    assert observed["order"] == ["mailbox", "coordinator"]
    assert observed["slot"] == datetime.fromisoformat("2026-11-01T11:00:00+08:00")
    assert observed["acquired_at"] == datetime.fromisoformat("2026-11-01T10:57:19+08:00")
    assert observed["source_names"] == [
        "lv_text_image",
        "subscription_video",
        "wechat_official_accounts",
        "xiaocao_handoff",
        "viewpoint_maintenance",
    ]
    assert observed["priorities"] == [10, 20, 25, 30, 40]
    assert observed["official_exclusions"] == ("a" * 64,)
    assert observed["xiaocao_exclusions"] == ("a" * 64,)


def test_status_audit_and_convergence_project_mailbox_repair_over_no_update(
    tmp_path,
):
    daily_dir = tmp_path / "daily"
    mailbox_dir = tmp_path / "mailbox"
    service = DailyCoordinator(
        daily_dir,
        mailbox_output_dir=mailbox_dir,
        now=Clock("2026-09-07T12:40:00+08:00"),
    )
    service.run([{
        "name": "xiaocao_handoff",
        "run": lambda: {"status": "no_update"},
    }])

    message_id = "a" * 64
    content_sha256 = "b" * 64
    progress = {
        "status": "repair_required",
        "ownership": "agent",
        "failure_fingerprint": "c" * 64,
        "failure_revision": "d" * 40,
        "next_action": "validate_repair_then_narrow_resume",
        "claim_receipt_summary": {
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    }
    ledger = MailboxLedger(mailbox_dir)
    ledger.append(
        "mailbox_message_attempted",
        occurred_at="2026-09-07T04:33:10.230Z",
        handoff_id=message_id,
        content_sha256=content_sha256,
    )
    ledger.append(
        "mailbox_message_waiting",
        occurred_at="2026-09-07T04:33:21.193Z",
        handoff_id=message_id,
        content_sha256=content_sha256,
        category="transport_error",
        code="opencli_command_failed",
        stage="browser_command",
        failure_fingerprint="c" * 64,
        failure_revision="d" * 40,
        writer_progress=progress,
    )

    status = service.status()
    assert status["status"] == "degraded"
    assert status["mailbox_progress"]["status"] == "repair_required"
    assert status["mailbox_progress"]["message_id"] == message_id
    assert status["mailbox_progress"]["failure_fingerprint"] == "c" * 64
    assert status["mailbox_progress"]["next_action"] == (
        "validate_repair_then_narrow_resume"
    )
    assert status["last_sweep"]["status"] == "repair_required"
    assert status["last_sweep"]["health"] == "degraded"
    assert status["last_sweep"]["sweep_status"] == "completed"
    assert status["last_sweep"]["sweep_health"] == "healthy"

    audit = service.audit()
    assert audit["status"] == "degraded"
    assert audit["operational_status"] == "degraded"
    assert audit["mailbox_progress"]["message_id"] == message_id
    assert audit["latest_repairs"][-1] == {
        "source": "kol.handoff",
        "repair_key": "c" * 64,
        "owner": "agent",
        "failure_fingerprint": "c" * 64,
        "next_action": "validate_repair_then_narrow_resume",
    }

    convergence = service.convergence_report(
        period_start="2026-09-07T00:00:00+08:00",
        period_end="2026-09-07T23:59:59+08:00",
    )
    assert convergence["status"] == "degraded"
    assert convergence["operational_status"] == "degraded"
    assert convergence["mailbox_progress"]["message_id"] == message_id


def test_official_decided_handoff_requires_durable_terminal_readback(
    tmp_path,
    monkeypatch,
):
    class FakeInbox:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "official"

        @staticmethod
        def get_item(handoff_id):
            assert handoff_id == "a" * 64
            return {"handoff_id": handoff_id, "status": "decided"}

        @staticmethod
        def verify_completed(handoff_id):
            assert handoff_id == "a" * 64
            raise EnrichmentError("official-account decision result changed")

    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
    )

    with pytest.raises(EnrichmentError, match="decision result changed"):
        runtime.wechat_official(handoff_id="a" * 64)


def test_official_decided_handoff_replays_durable_terminal(
    tmp_path,
    monkeypatch,
):
    handoff_id = "a" * 64
    terminal = {
        "kind": "source_event",
        "event_id": "source-1",
        "content_value": {"status": "promoted"},
        "gray_report": {"status": "published"},
        "alert": {"status": "delivered"},
        "book_kol_us": {"status": "no_trade"},
        "knowledge_effect": {"status": "reusable_knowledge"},
    }
    result_path = tmp_path / "result.json"
    result_path.write_text(
        json.dumps({"items": [{"daily_terminal": terminal}]}),
        encoding="utf-8",
    )

    class FakeInbox:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "official"

        @staticmethod
        def get_item(value):
            assert value == handoff_id
            return {"handoff_id": handoff_id, "status": "decided"}

        @staticmethod
        def verify_completed(value):
            assert value == handoff_id
            return {
                "handoff_id": handoff_id,
                "status": "decided",
                "decision_result_path": str(result_path),
            }

    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
    )

    result = runtime.wechat_official(handoff_id=handoff_id)

    assert result == {
        "status": "completed",
        "events": [terminal],
        "completed_handoff_ids": [handoff_id],
        "already_completed": True,
    }


def test_official_deleted_source_becomes_no_effect_terminal(tmp_path, monkeypatch):
    handoff_id = "a" * 64
    terminal = {
        "kind": "source_event",
        "event_id": "source-1",
        "content_value": {
            "status": "source_unavailable",
            "reason": "原始公众号文章已由作者删除，无法取得完整正文。",
        },
        "gray_report": {"status": "not_created"},
        "alert": {"status": "not_created"},
        "book_kol_us": {
            "book": "KOL-US",
            "paper_only": True,
            "status": "not_created",
            "reason": "原始公众号文章已由作者删除，无法取得完整正文。",
        },
        "knowledge_effect": {
            "status": "not_created",
            "reason": "原始公众号文章已由作者删除，无法取得完整正文。",
        },
        "coordinator_source_video_bytes": 0,
    }
    result_path = tmp_path / "result.json"
    result_path.write_text(
        json.dumps({"items": [{"daily_terminal": terminal}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    class FakeInbox:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "official"

        @staticmethod
        def get_item(value):
            assert value == handoff_id
            return {"handoff_id": handoff_id, "status": "imported"}

        @staticmethod
        def pending_items():
            return [{"handoff_id": handoff_id, "published_at": "2026-09-15"}]

        @staticmethod
        def acquire(_value, *, acquirer):
            raise EnrichmentDiagnosticError(
                "wechat_official_source_deleted",
                category="source_terminal",
                code="wechat_official_source_deleted",
                stage="wechat_official_validation",
            )

        @staticmethod
        def finalize_source_unavailable(value):
            assert value == handoff_id
            return {"decision_result_path": str(result_path)}

    class FakeAcquirer:
        def __init__(self, *_args, **_kwargs):
            pass

    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)
    monkeypatch.setattr(
        kol_daily_script,
        "OfficialAccountOpenCliAcquirer",
        FakeAcquirer,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
        opencli_profile=None,
    )

    result = runtime.wechat_official(handoff_id=handoff_id)

    assert result == {
        "status": "completed",
        "events": [terminal],
        "completed_handoff_ids": [handoff_id],
        "waiting_count": 0,
        "waiting_items": [],
    }


def test_mailbox_processor_imports_and_completes_only_target_official_handoff(
    tmp_path,
    monkeypatch,
):
    capsule = {
        "schema_version": 2,
        "handoff_id": "a" * 64,
        "handoff_sha256": "b" * 64,
        "content_transport": "public_url_only",
        "large_payload_local_bytes": 0,
    }
    calls: list[tuple[str, object]] = []

    class FakeInbox:
        def __init__(self, output_dir):
            calls.append(("inbox", output_dir))

        def import_capsule(self, value):
            calls.append(("import", value))
            return {"status": "accepted", "handoff_id": "a" * 64}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
    )

    def process_target(handoff_id=None):
        calls.append(("process", handoff_id))
        return {
            "status": "completed",
            "completed_handoff_ids": ["a" * 64],
        }

    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)
    monkeypatch.setattr(runtime, "wechat_official", process_target)

    result = runtime._process_mailbox_message({
        "message_id": "a" * 64,
        "payload": capsule,
    })

    assert result["business_complete"] is True
    assert calls == [
        ("inbox", tmp_path / "official"),
        ("import", capsule),
        ("process", "a" * 64),
    ]


def test_mailbox_processor_projects_official_comment_auth_as_user_action(
    tmp_path,
    monkeypatch,
):
    handoff_id = "a" * 64
    capsule = {
        "schema_version": 2,
        "handoff_id": handoff_id,
        "handoff_sha256": "b" * 64,
        "content_transport": "public_url_only",
        "large_payload_local_bytes": 0,
    }

    class FakeInbox:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "official"

        @staticmethod
        def import_capsule(value):
            assert value == capsule
            return {"status": "accepted", "handoff_id": handoff_id}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
    )

    def blocked(handoff_id=None):
        assert handoff_id == "a" * 64
        raise EnrichmentDiagnosticError(
            "wechat_official_comment_authentication_required",
            category="user_action",
            code="wechat_official_comment_authentication_required",
            stage="wechat_official_validation",
        )

    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)
    monkeypatch.setattr(runtime, "wechat_official", blocked)

    result = runtime._process_mailbox_message({
        "message_id": handoff_id,
        "payload": capsule,
    })

    assert result["business_complete"] is False
    assert result["user_action_required"] is True
    [waiting] = result["waiting_items"]
    assert waiting["identity"] == handoff_id
    assert waiting["blocker_identity"] == (
        "wechat-official-comment-authentication"
    )
    assert waiting["dedup_key"] == waiting["blocker_identity"]
    assert "评论区" in waiting["action"]


def test_mailbox_processor_binds_source_terminal_to_ack_progress(
    tmp_path,
    monkeypatch,
):
    handoff_id = "a" * 64
    capsule = {
        "schema_version": 2,
        "handoff_id": handoff_id,
        "handoff_sha256": "b" * 64,
        "content_transport": "public_url_only",
        "large_payload_local_bytes": 0,
    }
    terminal = {
        "kind": "source_event",
        "event_id": "source-1",
        "source_binding": {
            "source_identity": "source-1",
            "publication_version": "version-1",
        },
        "content_value": {
            "status": "promoted",
            "tier": "alert_eligible",
            "reason": "有当前决策价值。",
        },
        "gray_report": {
            "status": "published",
            "receipt": "gray-receipt",
            "detail_url": "https://reader.example/report-1",
            "terminal_order": 1,
        },
        "alert": {
            "status": "delivered",
            "receipt": "alert-receipt",
            "all_recipients": True,
            "stable_link_count": 1,
            "stable_report_url": "https://reader.example/report-1",
            "terminal_order": 3,
        },
        "book_kol_us": {
            "book": "KOL-US",
            "paper_only": True,
            "status": "no_trade",
            "reason": "没有可验证的美股入场条件。",
            "terminal_order": 2,
        },
        "knowledge_effect": {
            "status": "no_reusable_knowledge",
            "reason": "没有可复用的方法规则。",
        },
        "coordinator_source_video_bytes": 0,
    }

    class FakeInbox:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "official"

        @staticmethod
        def import_capsule(value):
            assert value == capsule
            return {"status": "accepted", "handoff_id": handoff_id}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
    )

    def process_target(handoff_id=None):
        assert handoff_id == "a" * 64
        return {
            "status": "completed",
            "completed_handoff_ids": [handoff_id],
            "events": [terminal],
        }

    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)
    monkeypatch.setattr(runtime, "wechat_official", process_target)

    result = runtime._process_mailbox_message({
        "message_id": handoff_id,
        "payload": capsule,
    })

    assert result["business_complete"] is True
    assert result["writer_progress"] == {
        "schema_version": 1,
        "status": "terminal",
        "ownership": "none",
        "retryability": "not_retryable",
        "item_identity": handoff_id,
        "stage": "mailbox_ack",
        "next_action": "stop",
        "content_terminal": "promoted",
        "gray_report_terminal": "published",
        "reminder_terminal": "delivered",
        "book_terminal": "no_trade",
        "knowledge_terminal": "no_reusable_knowledge",
        "ack_status": "acked",
        "new_external_effect_count": 2,
        "claim_receipt_summary": {
            "claim_count": 2,
            "receipt_count": 2,
            "uncertain_effect_count": 0,
        },
    }


def test_mailbox_processor_accepts_deleted_source_terminal(tmp_path, monkeypatch):
    handoff_id = "a" * 64
    capsule = {
        "schema_version": 2,
        "handoff_id": handoff_id,
        "handoff_sha256": "b" * 64,
        "content_transport": "public_url_only",
        "large_payload_local_bytes": 0,
    }
    reason = "原始公众号文章已由作者删除，无法取得完整正文。"
    terminal = {
        "kind": "source_event",
        "event_id": "source-1",
        "source_binding": {
            "source_identity": "source-1",
            "publication_version": "version-1",
        },
        "content_value": {
            "status": "source_unavailable",
            "reason": reason,
        },
        "gray_report": {"status": "not_created"},
        "alert": {"status": "not_created"},
        "book_kol_us": {
            "book": "KOL-US",
            "paper_only": True,
            "status": "not_created",
            "reason": reason,
        },
        "knowledge_effect": {
            "status": "not_created",
            "reason": reason,
        },
        "coordinator_source_video_bytes": 0,
    }

    class FakeInbox:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "official"

        @staticmethod
        def import_capsule(value):
            assert value == capsule
            return {"status": "accepted", "handoff_id": handoff_id}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_output_dir=tmp_path / "official",
    )
    runtime.wechat_official = lambda handoff_id=None: {
        "status": "completed",
        "completed_handoff_ids": [handoff_id],
        "events": [terminal],
    }
    monkeypatch.setattr(kol_daily_script, "OfficialAccountInbox", FakeInbox)

    result = runtime._process_mailbox_message({
        "message_id": handoff_id,
        "payload": capsule,
    })

    assert result["business_complete"] is True
    assert result["writer_progress"]["content_terminal"] == "source_unavailable"
    assert result["writer_progress"]["gray_report_terminal"] == "not_created"
    assert result["writer_progress"]["reminder_terminal"] == "not_created"
    assert result["writer_progress"]["book_terminal"] == "not_created"
    assert result["writer_progress"]["knowledge_terminal"] == "not_created"
    assert result["writer_progress"]["new_external_effect_count"] == 0
    assert result["writer_progress"]["claim_receipt_summary"] == {
        "claim_count": 0,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }


def test_mailbox_processor_reuses_post_handoff_video_runner_before_ack(
    tmp_path,
    monkeypatch,
):
    capsule = {
        "schema_version": 2,
        "handoff_id": "a" * 64,
        "handoff_sha256": "b" * 64,
        "capture_job_id": "kol-capture-one",
        "media_sha256": "c" * 64,
        "netdisk_job_snapshot": {"source_mode": "cloud_handoff"},
        "large_payload_local_bytes": 0,
    }
    calls: list[tuple[str, object]] = []

    class FakeService:
        def __init__(self, output_dir, *, decision_output):
            calls.append(("service", (output_dir, decision_output)))

        def import_handoff_capsule(self, value):
            calls.append(("import", value))
            return {"status": "handoff_imported"}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=tmp_path / "xiaocao",
        decision_output_dir=tmp_path / "decisions",
    )

    def process_target(handoff_id=None):
        calls.append(("process", handoff_id))
        return {
            "status": "completed",
            "completed_handoff_ids": ["a" * 64],
        }

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    monkeypatch.setattr(runtime, "xiaocao", process_target)

    result = runtime._process_mailbox_message({
        "message_id": "a" * 64,
        "payload": capsule,
    })

    assert result["business_complete"] is True
    assert calls == [
        ("service", (tmp_path / "xiaocao", tmp_path / "decisions")),
        ("import", capsule),
        ("process", "a" * 64),
    ]


def test_mailbox_processor_reports_unsupported_route_as_contract_error(
    tmp_path,
):
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace()

    with pytest.raises(EnrichmentDiagnosticError) as captured:
        runtime._process_mailbox_message({
            "message_id": "a" * 64,
            "payload": {"handoff_id": "a" * 64},
        })

    assert captured.value.diagnostic_category == "contract_error"
    assert captured.value.diagnostic_code == "mailbox_capsule_route_unsupported"
    assert captured.value.diagnostic_stage == "mailbox_routing"


@pytest.mark.parametrize("selector", ["handoff", "capture", "discovery"])
def test_xiaocao_completed_receipt_exposes_terminal_only_for_exact_readback(
    tmp_path,
    monkeypatch,
    selector,
):
    handoff_dir = tmp_path / "xiaocao" / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff_id = "a" * 64
    job_id = "kol-netdisk-completed"
    handoff = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "capture_job_id": "kol-completed",
        "netdisk_job_id": job_id,
        "published_at": "2026-08-07T20:00:00+08:00",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-completed.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )
    result_path = tmp_path / "decision-result.json"
    result_path.write_text(
        json.dumps({
            "status": "completed",
            "items": [{"daily_terminal": {"kind": "source_event"}}],
        }),
        encoding="utf-8",
    )

    class FakeNetdisk:
        @staticmethod
        def status(requested_job_id):
            assert requested_job_id == job_id
            return {
                "status": "decided",
                "decision_result_path": str(result_path),
                "decision_result_sha256": hashlib.sha256(
                    result_path.read_bytes()
                ).hexdigest(),
            }

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=tmp_path / "xiaocao",
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )

    selectors = {
        "handoff": {"handoff_id": handoff_id},
        "capture": {"only_identity": "kol-completed"},
        "discovery": {},
    }
    assert runtime.xiaocao(**selectors[selector]) == {
        "status": "completed",
        "events": [] if selector == "discovery" else [{"kind": "source_event"}],
        "completed_handoff_ids": [handoff_id],
    }


def test_xiaocao_wait_preserves_exact_transcript_poll_state(
    tmp_path,
    monkeypatch,
):
    handoff_dir = tmp_path / "xiaocao" / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff_id = "a" * 64
    media_sha256 = "b" * 64
    job_id = "kol-netdisk-current"
    handoff = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "capture_job_id": "kol-capture-current",
        "netdisk_job_id": job_id,
        "media_sha256": media_sha256,
        "media_basename": "current-compressed.mp4",
        "published_at": "2026-08-07T18:00:00+08:00",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-capture-current.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )

    class FakeNetdisk:
        @staticmethod
        def status(requested_job_id):
            assert requested_job_id == job_id
            return {"status": "transcript_claimed"}

        @staticmethod
        def advance_opencli(requested_job_id, **_kwargs):
            assert requested_job_id == job_id
            return {
                "status": "transcript_requested",
                "next_poll_not_before": "2026-08-07T21:08:10+08:00",
            }

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=tmp_path / "xiaocao",
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )

    result = runtime.xiaocao(handoff_id=handoff_id)

    assert result == {
        "status": "waiting",
        "waiting_count": 1,
        "waiting_items": [{
            "identity": "kol-capture-current",
            "version_key": media_sha256,
            "name": "current-compressed.mp4",
            "author": "小草",
            "status": "transcript_requested",
            "category": "provider_wait",
            "code": "transcript_pending",
            "stage": "cloud_transcript",
            "reconciliation": "exact_job_pending",
            "next_poll_not_before": "2026-08-07T21:08:10+08:00",
        }],
    }


def test_xiaocao_handoff_uses_dedicated_netdisk_session_for_resume(
    tmp_path,
    monkeypatch,
):
    handoff_dir = tmp_path / "xiaocao" / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff = {
        "schema_version": 1,
        "handoff_id": "a" * 64,
        "capture_job_id": "kol-capture-current",
        "netdisk_job_id": "kol-netdisk-current",
        "media_sha256": "b" * 64,
        "media_basename": "current-compressed.mp4",
        "published_at": "2026-08-07T18:00:00+08:00",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-capture-current.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )
    calls: list[str] = []

    class FakeNetdisk:
        @staticmethod
        def status(requested_job_id):
            assert requested_job_id == "kol-netdisk-current"
            return {"status": "transcript_claimed"}

        @staticmethod
        def advance_opencli(requested_job_id, **kwargs):
            assert requested_job_id == "kol-netdisk-current"
            calls.append(str(kwargs["session"]))
            return {
                "status": "transcript_requested",
                "next_poll_not_before": "2026-08-07T21:08:10+08:00",
            }

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=tmp_path / "xiaocao",
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        xiaocao_enrichment_session="site:baidu-netdisk",
        opencli_profile=None,
    )

    result = runtime.xiaocao(handoff_id=handoff["handoff_id"])

    assert calls == ["site:baidu-netdisk"]
    assert result["status"] == "waiting"


def test_xiaocao_ai_note_pretrigger_failure_preserves_no_click_resume_context(
    tmp_path,
    monkeypatch,
):
    handoff_dir = tmp_path / "xiaocao" / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff_id = "a" * 64
    media_sha256 = "b" * 64
    job_id = "kol-netdisk-current"
    handoff = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "capture_job_id": "kol-capture-current",
        "netdisk_job_id": job_id,
        "media_sha256": media_sha256,
        "media_basename": "current-compressed.mp4",
        "published_at": "2026-08-07T18:00:00+08:00",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-capture-current.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )

    advance_calls = 0

    class FakeNetdisk:
        @staticmethod
        def status(requested_job_id):
            assert requested_job_id == job_id
            if advance_calls == 0:
                return {"status": "transcript_ready"}
            return {
                "status": "ai_note_pretrigger_failed",
                "ai_note_trigger_attempt": 1,
                "ai_note_pretrigger_proof": {
                    "button_matches": 0,
                    "click_dispatched": False,
                    "target_bound": True,
                    "template_no": 1,
                },
            }

        @staticmethod
        def advance_opencli(requested_job_id, **_kwargs):
            nonlocal advance_calls
            assert requested_job_id == job_id
            advance_calls += 1
            if advance_calls == 1:
                raise EnrichmentError(
                    "Netdisk AI-note template submission failed"
                )
            return {
                "status": "ai_note_requested",
                "ai_note_trigger_attempt": 2,
                "next_poll_not_before": "2026-08-07T21:08:10+08:00",
            }

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=tmp_path / "xiaocao",
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )

    result = runtime.xiaocao(handoff_id=handoff_id)

    assert advance_calls == 2
    assert result == {
        "status": "waiting",
        "waiting_count": 1,
        "waiting_items": [{
            "identity": "kol-capture-current",
            "version_key": media_sha256,
            "name": "current-compressed.mp4",
            "author": "小草",
            "status": "ai_note_requested",
            "category": "provider_wait",
            "code": "ai_note_requested",
            "stage": "cloud_enrichment",
            "reconciliation": "exact_job_pending",
            "next_poll_not_before": "2026-08-07T21:08:10+08:00",
        }],
    }


def test_xiaocao_ai_note_claim_interruption_resumes_capture_without_reclick(
    tmp_path,
    monkeypatch,
):
    handoff_dir = tmp_path / "xiaocao" / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff_id = "a" * 64
    media_sha256 = "b" * 64
    job_id = "kol-netdisk-current"
    handoff = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "capture_job_id": "kol-capture-current",
        "netdisk_job_id": job_id,
        "media_sha256": media_sha256,
        "media_basename": "current-compressed.mp4",
        "published_at": "2026-08-07T18:00:00+08:00",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-capture-current.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )

    advance_calls = 0

    class FakeNetdisk:
        @staticmethod
        def status(requested_job_id):
            assert requested_job_id == job_id
            if advance_calls == 0:
                return {"status": "transcript_ready"}
            return {
                "status": "ai_note_claimed",
                "ai_note_trigger_attempt": 1,
            }

        @staticmethod
        def advance_opencli(requested_job_id, **_kwargs):
            nonlocal advance_calls
            assert requested_job_id == job_id
            advance_calls += 1
            if advance_calls == 1:
                raise EnrichmentError("OpenCLI browser command timed out")
            return {"status": "ai_note_claimed"}

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=tmp_path / "xiaocao",
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )

    result = runtime.xiaocao(handoff_id=handoff_id)

    assert advance_calls == 2
    assert result == {
        "status": "waiting",
        "waiting_count": 1,
        "waiting_items": [{
            "identity": "kol-capture-current",
            "version_key": media_sha256,
            "name": "current-compressed.mp4",
            "author": "小草",
            "status": "ai_note_claimed",
            "category": "provider_wait",
            "code": "ai_note_claimed",
            "stage": "cloud_enrichment",
            "reconciliation": "exact_job_pending",
        }],
    }


def test_xiaocao_validated_bundle_uses_message_handoff_binding(
    tmp_path,
    monkeypatch,
):
    xiaocao_output = tmp_path / "xiaocao"
    handoff_dir = xiaocao_output / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff_id = "a" * 64
    media_sha256 = "b" * 64
    capture_job_id = "kol-capture-current"
    job_id = "kol-netdisk-current"
    transcript_path = tmp_path / "transcript.txt"
    transcript_path.write_text("测试逐字稿", encoding="utf-8")
    transcript_sha256 = hashlib.sha256(transcript_path.read_bytes()).hexdigest()
    handoff = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "capture_job_id": capture_job_id,
        "netdisk_job_id": job_id,
        "media_sha256": media_sha256,
        "media_basename": "current-compressed.mp4",
        "published_at": "2026-08-07T18:00:00+08:00",
        "source_published_at": "2026-07-23T17:07:00+08:00",
        "source_event_date": "2026-07-23",
        "source_event_date_precision": "day",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / "kol-capture-current.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )
    bundle_path = tmp_path / "validated_bundle.json"
    bundle_path.write_text("{}", encoding="utf-8")
    result_path = tmp_path / "decision-result.json"
    result_path.write_text(
        json.dumps({
            "status": "completed",
            "items": [{"daily_terminal": {"kind": "source_event"}}],
        }),
        encoding="utf-8",
    )
    validation: dict[str, object] = {}

    class FakeNetdisk:
        @staticmethod
        def status(requested_job_id):
            assert requested_job_id == job_id
            return {
                "status": "verified",
                "transcript_path": str(transcript_path),
                "transcript_sha256": transcript_sha256,
            }

        @staticmethod
        def decide(requested_job_id, **_kwargs):
            assert requested_job_id == job_id
            return {"decision_result_path": str(result_path)}

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    def validate(_bundle_path, **kwargs):
        validation.update(kwargs)
        return {"items": [{}]}

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    semantic_inputs = []
    monkeypatch.setattr(
        kol_daily_script,
        "_persist_semantic_request",
        lambda payload, **_kwargs: semantic_inputs.append(payload) or {"event": "daily_analysis_input_required"},
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_read_agent_path",
        lambda *_args, **_kwargs: bundle_path,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_require_canonical_semantic_artifact",
        lambda path, _request: path,
    )
    monkeypatch.setattr(kol_daily_script, "validate_decision_bundle", validate)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=xiaocao_output,
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )
    contexts = []
    runtime._pipeline = lambda context: contexts.append(context) or object()

    result = runtime.xiaocao(handoff_id=handoff_id)

    assert result["status"] == "completed"
    assert validation["handoff_id"] == handoff_id
    assert validation["source_identity"] == capture_job_id
    assert contexts[0].source_published_at == "2026-07-23T17:07:00+08:00"
    assert semantic_inputs[0]["published_at"] == "2026-07-23T17:07:00+08:00"
    assert semantic_inputs[0]["handoff_published_at"] == "2026-08-07T18:00:00+08:00"
    assert semantic_inputs[0]["source_event_date_precision"] == "day"


def test_xiaocao_resume_reuses_persisted_validated_bundle_without_stdin(
    tmp_path,
    monkeypatch,
):
    xiaocao_output = tmp_path / "xiaocao"
    handoff_dir = xiaocao_output / "imported_handoffs"
    handoff_dir.mkdir(parents=True)
    handoff_id = "a" * 64
    capture_job_id = "kol-capture-current"
    job_id = "kol-netdisk-current"
    transcript_path = tmp_path / "transcript.txt"
    transcript_path.write_text("测试逐字稿", encoding="utf-8")
    transcript_sha256 = hashlib.sha256(transcript_path.read_bytes()).hexdigest()
    handoff = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "capture_job_id": capture_job_id,
        "netdisk_job_id": job_id,
        "media_sha256": "b" * 64,
        "media_basename": "current-compressed.mp4",
        "published_at": "2026-08-07T18:00:00+08:00",
        "large_payload_local_bytes": 0,
    }
    handoff["handoff_sha256"] = _canonical_sha256(handoff)
    (handoff_dir / f"{capture_job_id}.json").write_text(
        json.dumps(handoff),
        encoding="utf-8",
    )
    artifact_dir = xiaocao_output / "semantic_requests" / capture_job_id
    artifact_dir.mkdir(parents=True)
    bundle_path = artifact_dir / "validated_bundle.json"
    bundle_path.write_text("{}", encoding="utf-8")
    result_path = tmp_path / "decision-result.json"
    result_path.write_text(
        json.dumps({
            "status": "completed",
            "items": [{"daily_terminal": {"kind": "source_event"}}],
        }),
        encoding="utf-8",
    )
    consumed: dict[str, object] = {}

    class FakeNetdisk:
        @staticmethod
        def status(requested_job_id):
            assert requested_job_id == job_id
            return {
                "status": "verified",
                "transcript_path": str(transcript_path),
                "transcript_sha256": transcript_sha256,
            }

        @staticmethod
        def decide(requested_job_id, **_kwargs):
            assert requested_job_id == job_id
            return {"decision_result_path": str(result_path)}

    class FakeService:
        def __init__(self, *_args, **_kwargs):
            self.netdisk = FakeNetdisk()

    monkeypatch.setattr(kol_daily_script, "XiaocaoLiveService", FakeService)
    monkeypatch.setattr(
        kol_daily_script,
        "_read_agent_path",
        lambda *_args, **_kwargs: pytest.fail("persisted bundle must avoid stdin"),
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_require_canonical_semantic_artifact",
        lambda path, _request: path,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_record_structured_input_consumption",
        lambda request, **kwargs: consumed.update(request=request, **kwargs),
    )
    monkeypatch.setattr(
        kol_daily_script,
        "validate_decision_bundle",
        lambda *_args, **_kwargs: {"items": [{}]},
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        xiaocao_output_dir=xiaocao_output,
        decision_output_dir=tmp_path / "decisions",
        enrichment_session="xiaocao-lv-subscription",
        opencli_profile=None,
    )
    runtime._pipeline = lambda _context: object()

    result = runtime.xiaocao(handoff_id=handoff_id)

    assert result["status"] == "completed"
    assert consumed["field"] == "bundle_path"
    assert consumed["path"] == bundle_path.resolve()
    assert consumed["request"]["artifact_dir"] == str(artifact_dir.resolve())
    assert consumed["request"]["analysis_request_path"] == str(
        (artifact_dir / "analysis_request.json").resolve()
    )


def test_capture_local_cli_follows_exact_cloud_handoff_in_same_process(
    tmp_path,
    monkeypatch,
):
    observed: dict[str, object] = {"coordinator_runs": 0, "follow_calls": []}

    class FakeCoordinator:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "daily"
            self.delegate = DailyCoordinator(output_dir)

        def _source_locked(self, source):
            observed["follow_source"] = source
            return self.delegate._source_locked(source)

        def run(self, sources, *, blocker_sender, allow_early_start=False, automation_slot_start=None, automation_acquired_at=None):
            observed["coordinator_runs"] = int(observed["coordinator_runs"]) + 1
            assert [source["name"] for source in sources] == [
                "xiaocao_wechat_live",
                "wechat_official_accounts",
            ]
            assert callable(blocker_sender)
            return {
                "status": "completed",
                "silent": True,
                "source_results": [{
                    "name": "xiaocao_wechat_live",
                    "status": "waiting",
                    "waiting_items": [{
                        "identity": "kol-wechat-current",
                        "capture_job_id": "kol-capture-current",
                        "status": "upload_claimed",
                        "stage": "cloud_handoff",
                    }],
                }, {
                    "name": "wechat_official_accounts",
                    "status": "no_update",
                }],
            }

    follow_results = iter([
        {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [{
                "identity": "kol-wechat-current",
                "capture_job_id": "kol-capture-current",
                "status": "upload_claimed",
                "stage": "cloud_handoff",
            }],
        },
        {
            "status": "no_update",
            "handoff_dispatched": True,
            "identity": "kol-wechat-current",
            "capture_job_id": "kol-capture-current",
        },
    ])

    def follow(self, identity, capture_job_id):
        observed["follow_calls"].append((identity, capture_job_id))
        return next(follow_results)

    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(
        DailyRuntime,
        "xiaocao_cloud_handoff",
        follow,
        raising=False,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_cloud_handoff_sleep",
        lambda seconds: observed.setdefault("sleeps", []).append(seconds),
        raising=False,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "capture-local",
            "--output-dir",
            str(tmp_path / "daily"),
            "--mailbox-output-dir",
            str(tmp_path / "mailbox"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["coordinator_runs"] == 1
    assert observed["follow_source"] == "xiaocao_wechat_live"
    assert observed["follow_calls"] == [
        ("kol-wechat-current", "kol-capture-current"),
        ("kol-wechat-current", "kol-capture-current"),
    ]
    assert observed["sleeps"] == [30]


def test_capture_local_reconciles_mailbox_before_one_discovery_sweep(
    tmp_path,
    monkeypatch,
    capsys,
):
    calls: list[str] = []

    class FakeCoordinator:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "daily"

        def run(self, sources, *, blocker_sender, allow_early_start=False, automation_slot_start=None, automation_acquired_at=None):
            calls.append("sweep")
            assert len(sources) == 2
            assert callable(blocker_sender)
            return {"status": "completed", "silent": True, "source_results": []}

    def reconcile(self):
        calls.append("reconcile")
        return [{
            "object": "[文章] 测试交接",
            "status": "全部完成",
            "handoff_id": "a" * 64,
        }]

    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(
        DailyRuntime,
        "reconcile_local_mailbox",
        reconcile,
        raising=False,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "capture-local",
            "--output-dir",
            str(tmp_path / "daily"),
            "--mailbox-output-dir",
            str(tmp_path / "mailbox"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert calls == ["reconcile", "sweep"]
    assert json.loads(capsys.readouterr().out)["mailbox_reconciliation"] == [{
        "object": "[文章] 测试交接",
        "status": "全部完成",
        "handoff_id": "a" * 64,
    }]


def test_capture_wechat_official_cli_runs_only_local_official_account_source(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    def capture(self):
        assert not hasattr(self, "client")
        observed["args"] = self.args
        return {"status": "completed", "dispatched": 2}

    monkeypatch.setattr(DailyRuntime, "wechat_official_local", capture)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "capture-wechat-official",
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["args"].output_dir == tmp_path / "daily"
    assert json.loads(capsys.readouterr().out) == {
        "status": "completed",
        "dispatched": 2,
    }


def test_capture_xiaocao_handoff_cli_runs_only_read_only_handoff_recovery(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    def recover(self):
        assert not hasattr(self, "client")
        observed["args"] = self.args
        return {"status": "no_update", "handoff_dispatched": True}

    monkeypatch.setattr(DailyRuntime, "xiaocao_handoff_local", recover)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "capture-xiaocao-handoff",
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["args"].output_dir == tmp_path / "daily"
    assert json.loads(capsys.readouterr().out) == {
        "status": "no_update",
        "handoff_dispatched": True,
    }


def test_process_wechat_official_cli_runs_only_the_remote_inbox(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    class FakeRuntime:
        def __init__(self, args):
            observed["args"] = args

        @staticmethod
        def wechat_official():
            observed["called"] = True
            return {"status": "completed", "events": [{"event_id": "article"}]}

    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "process-wechat-official",
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["called"] is True
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "completed"
    assert output["events"] == [{"event_id": "article"}]
    assert output["writer_progress"]["status"] == "terminal"


def test_process_xiaocao_handoff_cli_runs_only_remote_post_handoff(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    class FakeRuntime:
        def __init__(self, args):
            observed["args"] = args

        @staticmethod
        def xiaocao():
            observed["called"] = True
            return {"status": "completed", "events": [{"event_id": "video"}]}

    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "process-xiaocao-handoff",
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["called"] is True
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "completed"
    assert output["events"] == [{"event_id": "video"}]
    assert output["writer_progress"]["status"] == "terminal"


def test_resume_mailbox_cli_runs_only_exact_repair_target(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    class FakeRuntime:
        def __init__(self, args):
            observed["args"] = args

        @staticmethod
        def resume_mailbox(message_id, *, repair_revision):
            observed["resume"] = (message_id, repair_revision)
            return {
                "status": "waiting",
                "attempted_message_ids": [message_id],
                "acked_message_ids": [],
                "waiting_message_ids": [message_id],
                "items": [],
            }

    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "resume-mailbox",
            "--mailbox-message-id",
            "a" * 64,
            "--repair-revision",
            "b" * 40,
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["resume"] == ("a" * 64, "b" * 40)
    assert json.loads(capsys.readouterr().out) == {
        "mailbox_repair_resume": {
            "status": "waiting",
            "attempted_message_ids": ["a" * 64],
            "acked_message_ids": [],
            "waiting_message_ids": ["a" * 64],
            "items": [],
        },
    }


def test_resume_mailbox_cli_allows_repository_head_default(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    class FakeRuntime:
        def __init__(self, args):
            observed["args"] = args

        @staticmethod
        def resume_mailbox(message_id, *, repair_revision):
            observed["resume"] = (message_id, repair_revision)
            return {"status": "completed"}

    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "resume-mailbox",
            "--mailbox-message-id",
            "a" * 64,
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["resume"] == ("a" * 64, None)
    assert json.loads(capsys.readouterr().out) == {
        "mailbox_repair_resume": {"status": "completed"},
    }


def test_resume_source_wait_cli_uses_only_exact_persisted_item(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    class FakeRuntime:
        def __init__(self, args):
            observed["args"] = args

        @staticmethod
        def videos_narrow_resume(surface):
            observed["surface"] = surface
            return {"status": "no_update"}

    class FakeCoordinator:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "daily"

        @staticmethod
        def resume_wait(source, *, item_identity):
            observed["item_identity"] = item_identity
            outcome = source["narrow_resume"](
                f"{source['name']}:{item_identity}"
            )
            return {
                "status": "completed",
                "continuation_only": True,
                "source_result": outcome,
            }

    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "resume-source-wait",
            "--source-adapter",
            "subscription_video",
            "--source-identity",
            "latest-video",
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["item_identity"] == "latest-video"
    assert observed["surface"] == "subscription_video:latest-video"
    assert json.loads(capsys.readouterr().out) == {
        "source_wait_resume": {
            "status": "completed",
            "continuation_only": True,
            "source_result": {
                "status": "no_update",
                "resume_policy": "stop",
                "writer_progress": {
                    "schema_version": 1,
                    "status": "terminal",
                    "ownership": "none",
                    "retryability": "not_retryable",
                    "item_identity": "subscription_video:source",
                    "stage": "source_run",
                    "next_action": "stop",
                    "content_terminal": "no_update",
                    "gray_report_terminal": "not_created",
                    "reminder_terminal": "not_created",
                    "book_terminal": "not_created",
                    "knowledge_terminal": "not_created",
                    "ack_status": "not_applicable",
                    "new_external_effect_count": 0,
                    "claim_receipt_summary": {
                        "claim_count": 0,
                        "receipt_count": 0,
                        "uncertain_effect_count": 0,
                    },
                },
            },
        },
    }


def test_resume_source_user_action_cli_uses_only_exact_source(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}

    class FakeRuntime:
        def __init__(self, args):
            observed["args"] = args

        @staticmethod
        def videos_narrow_resume(surface):
            observed["surface"] = surface
            return {"status": "no_update"}

    class FakeCoordinator:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "daily"

        @staticmethod
        def resume_user_action(source, *, item_identity):
            observed["item_identity"] = item_identity
            outcome = source["narrow_resume"](item_identity)
            return {
                "status": "completed",
                "continuation_only": True,
                "source_result": outcome,
            }

    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "resume-source-user-action",
            "--source-adapter",
            "subscription_video",
            "--source-identity",
            "subscription_video:source",
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["item_identity"] == "subscription_video:source"
    assert observed["surface"] == "subscription_video:source"
    assert json.loads(capsys.readouterr().out) == {
        "source_user_action_resume": {
            "status": "completed",
            "continuation_only": True,
            "source_result": {
                "status": "no_update",
                "resume_policy": "stop",
                "writer_progress": {
                    "schema_version": 1,
                    "status": "terminal",
                    "ownership": "none",
                    "retryability": "not_retryable",
                    "item_identity": "subscription_video:source",
                    "stage": "source_run",
                    "next_action": "stop",
                    "content_terminal": "no_update",
                    "gray_report_terminal": "not_created",
                    "reminder_terminal": "not_created",
                    "book_terminal": "not_created",
                    "knowledge_terminal": "not_created",
                    "ack_status": "not_applicable",
                    "new_external_effect_count": 0,
                    "claim_receipt_summary": {
                        "claim_count": 0,
                        "receipt_count": 0,
                        "uncertain_effect_count": 0,
                    },
                },
            },
        },
    }


def test_reconcile_source_effect_cli_uses_declared_readback_only(
    tmp_path,
    monkeypatch,
    capsys,
):
    observed: dict[str, object] = {}
    progress = WriterProgress.reconcile_required(
        item_identity="video-1",
        stage="cloud_transfer_reconciliation",
        effect_kind="cloud_transfer",
        claim_identity="lv_transfer:version-1:claim-1",
        readback_operation="read_lv_transfer_claim_receipt",
        claim_receipt_summary={
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 1,
        },
    )

    class FakeRuntime:
        def __init__(self, args):
            observed["args"] = args

        @staticmethod
        def videos_reconcile(seen):
            observed["progress"] = seen
            return {"outcome": {"status": "no_update"}}

    class FakeCoordinator:
        def __init__(self, output_dir):
            assert output_dir == tmp_path / "daily"

        @staticmethod
        def resume_reconciliation(source, *, progress):
            observed["source"] = source["name"]
            source["reconcile"](progress)
            return {"status": "completed", "continuation_only": True}

    monkeypatch.setattr(kol_daily_script, "DailyRuntime", FakeRuntime)
    monkeypatch.setattr(kol_daily_script, "DailyCoordinator", FakeCoordinator)
    monkeypatch.setattr(
        kol_daily_script,
        "_source_effect_reconciliation_progress",
        lambda _service, adapter, identity, **_kwargs: (
            progress
            if (adapter, identity) == ("subscription_video", "video-1")
            else pytest.fail("readback binding changed")
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "kol_daily.py",
            "reconcile-source-effect",
            "--source-adapter",
            "subscription_video",
            "--source-identity",
            "video-1",
            "--output-dir",
            str(tmp_path / "daily"),
        ],
    )

    assert kol_daily_script.main() == 0
    assert observed["source"] == "subscription_video"
    assert observed["progress"] == progress
    assert json.loads(capsys.readouterr().out) == {
        "source_effect_reconciliation": {
            "status": "completed",
            "continuation_only": True,
        },
    }


def test_daily_runtime_runs_wechat_official_account_subscription(
    tmp_path,
    monkeypatch,
):
    calls: list[tuple[str, object]] = []

    class FakeReader:
        def __init__(self, publishers, *, executable, within):
            calls.append(("reader", (publishers, executable, within)))

        def __call__(self):
            return {"updates": [], "failures": []}

    class FakeSubscription:
        def __init__(
            self,
            output_dir,
            *,
            reader,
            handoff_exchange,
            publishers,
        ):
            assert isinstance(reader, FakeReader)
            assert callable(handoff_exchange)
            calls.append(("subscription", (output_dir, publishers)))

        def run_once(self):
            calls.append(("run", None))
            return {"status": "no_update"}

    monkeypatch.setattr(
        kol_daily_script,
        "WechatCliOfficialAccountReader",
        FakeReader,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "OfficialAccountSubscription",
        FakeSubscription,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        wechat_official_publishers=("刘少狙击营", "A也叫艾利克斯"),
        wechat_official_output_dir=tmp_path / "official",
        wechat_official_within="48h",
        wechat_cli=tmp_path / "wechat-cli",
    )

    assert runtime.wechat_official_local() == {"status": "no_update"}
    assert calls == [
        (
            "reader",
            (
                ("刘少狙击营", "A也叫艾利克斯"),
                tmp_path / "wechat-cli",
                "48h",
            ),
        ),
        (
            "subscription",
            (
                tmp_path / "official",
                ("刘少狙击营", "A也叫艾利克斯"),
            ),
        ),
        ("run", None),
    ]


def test_daily_runner_is_silent_outside_beijing_daytime_window(tmp_path):
    calls: list[str] = []
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-07-27T06:59:00+08:00"),
    )

    result = service.run(
        [{"name": "lv", "priority": 10, "run": lambda: calls.append("lv")}]
    )

    assert result == {
        "status": "outside_window",
        "silent": True,
        "beijing_time": "2026-07-27T06:59:00+08:00",
    }
    assert calls == []
    assert not service.events_path.exists()


def test_daily_runner_records_one_short_lived_no_update_sweep(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-07-27T07:00:00+08:00"),
    )

    result = service.run(
        [
            {
                "name": "lv",
                "priority": 10,
                "run": lambda: {"status": "no_update"},
            },
            {
                "name": "lucifer",
                "priority": 20,
                "run": lambda: {"status": "no_update"},
            },
        ]
    )

    assert result["status"] == "completed"
    assert result["silent"] is True
    assert [
        (row["name"], row["status"])
        for row in result["source_results"]
    ] == [("lv", "no_update"), ("lucifer", "no_update")]
    assert all(
        WriterProgress.from_dict(row["writer_progress"]).status == "terminal"
        for row in result["source_results"]
    )
    assert service.status()["last_sweep"]["status"] == "completed"
    assert service.status()["last_sweep"]["health"] == "healthy"
    assert [
        (row["name"], row["status"])
        for row in service.status()["last_sweep"]["source_states"]
    ] == [("lv", "no_update"), ("lucifer", "no_update")]
    progress_rows = [
        row for row in service.events()
        if row["event"] == "source_progressed"
    ]
    assert [row["progress"]["status"] for row in progress_rows] == [
        "terminal",
        "terminal",
    ]
    assert service.audit()["coordinator_source_video_bytes"] == 0


def test_continue_progress_is_consumed_in_process_through_declared_next_stage(
    tmp_path,
):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-08T07:30:00+08:00"),
    )
    calls = []
    first = WriterProgress.continue_(
        item_identity="item-1",
        completed_stage="discovery",
        next_stage="download",
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    )
    terminal = WriterProgress.terminal(
        item_identity="item-1",
        stage="download",
        content_terminal="no_update",
        gray_report_terminal="not_created",
        reminder_terminal="not_created",
        book_terminal="not_created",
        knowledge_terminal="not_created",
        ack_status="not_applicable",
        new_external_effect_count=0,
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    )

    result = service.run([{
        "name": "lv_text_image",
        "run": lambda: {
            "status": "waiting",
            "writer_progress": first.to_dict(),
        },
        "continue": lambda next_stage: (
            calls.append(next_stage)
            or {
                "status": "no_update",
                "writer_progress": terminal.to_dict(),
            }
        ),
    }])

    assert calls == ["download"]
    assert result["source_results"][0]["status"] == "no_update"
    progress_rows = [
        row["progress"]["status"]
        for row in service.events()
        if row["event"] == "source_progressed"
    ]
    assert progress_rows == ["continue", "terminal"]


def test_reconcile_progress_uses_authoritative_readback_handler_before_source(
    tmp_path,
):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    calls = []

    def uncertain():
        calls.append("source")
        return {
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
        }

    service.run([{"name": "lv_text_image", "run": uncertain}])
    clock.value = datetime.fromisoformat("2026-08-08T08:30:00+08:00")

    def reconciled(progress):
        calls.append(progress.details["readback_operation"])
        return {
            "outcome": {"status": "no_update"},
            "reconciliation_receipt": {
                "event": "reconciliation_completed",
                "claim_identity": progress.details["claim_identity"],
                "readback_operation": progress.details["readback_operation"],
                "readback_evidence_sha256": hashlib.sha256(
                    b'{"status":"no_update"}'
                ).hexdigest(),
                "external_business_effects_replayed": False,
            },
        }

    result = service.run([{
        "name": "lv_text_image",
        "run": lambda: (_ for _ in ()).throw(
            AssertionError("reconciliation must precede the source runner")
        ),
        "reconcile": reconciled,
    }])

    assert calls == ["source", "read_gray_report_receipt"]
    assert result["source_results"][0]["status"] == "no_update"


def test_reconciliation_without_authoritative_receipt_becomes_agent_repair(
    tmp_path,
):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    service.run([{
        "name": "lv_text_image",
        "run": lambda: {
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
    }])
    clock.value = datetime.fromisoformat("2026-08-08T08:30:00+08:00")

    result = service.run([{
        "name": "lv_text_image",
        "run": lambda: (_ for _ in ()).throw(
            AssertionError("ordinary runner must stay suppressed")
        ),
        "reconcile": lambda _progress: {"status": "no_update"},
    }])

    source = result["source_results"][0]
    assert source["repair_required"] is True
    assert source["writer_progress"]["ownership"] == "agent"
    assert source["failure"]["category"] == "control_plane_handler_error"


def test_structured_input_resume_uses_bound_handler_instead_of_source(tmp_path):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    calls = []
    service.run([{
        "name": "lv_text_image",
        "run": lambda: {
            "status": "waiting",
            "waiting_items": [{
                "identity": "item-1",
                "version_key": "version-1",
                "stage": "waiting_semantic_input",
                "evidence_sha256": "b" * 64,
            }],
        },
    }])
    clock.value = datetime.fromisoformat("2026-08-08T08:30:00+08:00")

    result = service.run([{
        "name": "lv_text_image",
        "run": lambda: (_ for _ in ()).throw(
            AssertionError("ordinary runner must stay suppressed")
        ),
        "structured_input": lambda progress: (
            calls.append(progress.item_identity)
            or {
                "outcome": {"status": "no_update"},
                "structured_input_receipt": {
                    "event": "structured_input_consumed",
                    "request_id": progress.details["request_id"],
                    "request_schema_version": 1,
                    "response_field": progress.details["response_field"],
                    "immutable_bindings_sha256": hashlib.sha256(
                        json.dumps(
                            progress.details["immutable_bindings"],
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode()
                    ).hexdigest(),
                    "request_sha256": "c" * 64,
                    "response_sha256": "d" * 64,
                },
            }
        ),
    }])

    assert calls == ["item-1"]
    assert result["source_results"][0]["status"] == "no_update"


def test_resume_structured_input_consumes_exact_request_without_new_sweep(
    tmp_path,
):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    service.run([{
        "name": "subscription_video",
        "run": lambda: {"status": "no_update"},
    }])
    progress = WriterProgress.structured_input(
        item_identity="video-1",
        stage="waiting_semantic_input",
        request_kind="subscription_video_analysis_input_required",
        request_id="request-1",
        request_schema_version=1,
        immutable_bindings={
            "identity": "video-1",
            "version_key": "version-1",
            "evidence_sha256": "b" * 64,
        },
        response_field="bundle_path",
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    )
    receipt = {
        "event": "structured_input_consumed",
        "request_id": "request-1",
        "request_schema_version": 1,
        "response_field": "bundle_path",
        "immutable_bindings_sha256": hashlib.sha256(
            json.dumps(
                progress.details["immutable_bindings"],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
        "request_sha256": "c" * 64,
        "response_sha256": "d" * 64,
    }

    result = service.resume_structured_input(
        {
            "name": "subscription_video",
            "structured_input": lambda seen: {
                "outcome": {"status": "no_update"},
                "structured_input_receipt": receipt,
            },
        },
        progress=progress,
    )

    assert result["continuation_only"] is True
    assert result["health"] == "healthy"
    source = result["source_result"]
    assert source["status"] == "no_update"
    assert source["structured_input_receipt"] == receipt
    assert source["writer_progress"]["status"] == "terminal"


def test_structured_input_resume_finds_originating_sweep_after_newer_sweep(
    tmp_path,
):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    service.run([{
        "name": "lv_text_image",
        "run": lambda: {
            "status": "waiting",
            "waiting_items": [{
                "identity": "item-1",
                "version_key": "version-1",
                "stage": "waiting_semantic_input",
                "evidence_sha256": "b" * 64,
            }],
        },
    }])
    progress = WriterProgress.from_dict(next(
        row["progress"]
        for row in service.events()
        if row.get("event") == "source_progressed"
        and row.get("source") == "lv_text_image"
    ))

    service.run([{
        "name": "subscription_video",
        "run": lambda: {"status": "no_update"},
    }])

    def handler(seen):
        return {
            "outcome": {"status": "no_update"},
            "structured_input_receipt": {
                "event": "structured_input_consumed",
                "request_id": seen.details["request_id"],
                "request_schema_version": 1,
                "response_field": seen.details["response_field"],
                "immutable_bindings_sha256": hashlib.sha256(
                    json.dumps(
                        seen.details["immutable_bindings"],
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
                "request_sha256": "c" * 64,
                "response_sha256": "d" * 64,
            },
        }

    result = service.resume_structured_input(
        {"name": "lv_text_image", "structured_input": handler},
        progress=progress,
    )

    assert result["source_result"]["name"] == "lv_text_image"
    assert result["continuation_only"] is True
    assert any(
        row["name"] == "lv_text_image"
        for row in service.status()["last_sweep"]["source_states"]
    )


def test_resume_reconciliation_projects_readback_terminal_without_replay(
    tmp_path,
):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    service.run([{
        "name": "subscription_video",
        "run": lambda: {"status": "no_update"},
    }])
    progress = WriterProgress.reconcile_required(
        item_identity="video-1",
        stage="business_terminal_reconciliation",
        effect_kind="source_terminal",
        claim_identity="terminal-claim-1",
        readback_operation="read_subscription_video_terminal_receipts",
        claim_receipt_summary={
            "claim_count": 2,
            "receipt_count": 2,
            "uncertain_effect_count": 0,
        },
    )
    terminal = {
        "kind": "source_event",
        "event_id": "video-1",
        "content_value": {
            "status": "promoted",
            "tier": "report_only",
            "reason": "值得归档，但没有即时动作。",
        },
        "gray_report": {
            "status": "published",
            "receipt": "publish-1",
            "detail_url": "https://example.test/report-1",
            "terminal_order": 1,
        },
        "alert": {
            "status": "not_eligible",
            "reason": "没有即时动作。",
            "terminal_order": 3,
        },
        "book_kol_us": {
            "book": "KOL-US",
            "paper_only": True,
            "status": "no_trade",
            "reason": "没有完整执行参数。",
            "terminal_order": 2,
        },
        "coordinator_source_video_bytes": 0,
    }
    readback = {
        "status": "no_update",
        "terminal_event": terminal,
        "external_business_effects_replayed": False,
    }
    receipt = {
        "event": "reconciliation_completed",
        "claim_identity": "terminal-claim-1",
        "readback_operation": "read_subscription_video_terminal_receipts",
        "readback_evidence_sha256": hashlib.sha256(
            json.dumps(
                readback,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
        "external_business_effects_replayed": False,
    }

    result = service.resume_reconciliation(
        {
            "name": "subscription_video",
            "reconcile": lambda _progress: {
                "outcome": readback,
                "reconciliation_receipt": receipt,
            },
        },
        progress=progress,
    )

    assert result["health"] == "healthy"
    assert result["source_result"]["status"] == "completed"
    assert result["source_result"]["writer_progress"]["status"] == "terminal"
    assert (
        result["source_result"]["writer_progress"]["new_external_effect_count"]
        == 0
    )
    assert result["source_result"]["writer_progress"]["item_identity"] == "video-1"
    assert result["source_result"]["events"] == [terminal]


def test_resume_reconciliation_records_following_agent_repair(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-11T08:40:00+08:00"),
    )
    service.run([{
        "name": "subscription_video",
        "run": lambda: {"status": "no_update"},
    }])
    progress = WriterProgress.reconcile_required(
        item_identity="video-1",
        stage="cloud_transfer_reconciliation",
        effect_kind="cloud_transfer",
        claim_identity="lv_transfer:version-1:claim-1",
        readback_operation="read_lv_transfer_claim_receipt",
        claim_receipt_summary={
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 1,
        },
    )
    outcome = {
        "status": "waiting",
        "waiting_count": 1,
        "waiting_items": [{
            "identity": "video-1",
            "version_key": "version-1",
            "stage": "source_run",
            "failure": {
                "category": "internal_state_error",
                "code": "cloud_transfer_unobserved_reconciled_absent",
                "stage": "source_run",
                "retryable": False,
            },
        }],
    }
    receipt = {
        "event": "reconciliation_completed",
        "claim_identity": "lv_transfer:version-1:claim-1",
        "readback_operation": "read_lv_transfer_claim_receipt",
        "readback_evidence_sha256": hashlib.sha256(
            json.dumps(
                outcome,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
        "external_business_effects_replayed": False,
    }

    result = service.resume_reconciliation(
        {
            "name": "subscription_video",
            "reconcile": lambda _progress: {
                "outcome": outcome,
                "reconciliation_receipt": receipt,
            },
        },
        progress=progress,
    )

    following = WriterProgress.from_dict(
        result["source_result"]["writer_progress"]
    )
    assert following.status == "repair_required"
    assert service.convergence.active_progress(
        "subscription_video"
    ) == following


def test_structured_input_without_consumption_receipt_becomes_agent_repair(
    tmp_path,
):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    service.run([{
        "name": "lv_text_image",
        "run": lambda: {
            "status": "waiting",
            "waiting_items": [{
                "identity": "item-1",
                "version_key": "version-1",
                "stage": "waiting_semantic_input",
                "evidence_sha256": "b" * 64,
            }],
        },
    }])
    clock.value = datetime.fromisoformat("2026-08-08T08:30:00+08:00")

    result = service.run([{
        "name": "lv_text_image",
        "run": lambda: (_ for _ in ()).throw(AssertionError),
        "structured_input": lambda _progress: {"status": "no_update"},
    }])

    source = result["source_results"][0]
    assert source["repair_required"] is True
    assert source["failure"]["category"] == "control_plane_handler_error"


@pytest.mark.parametrize("summary", [
    {"claim_count": 0, "receipt_count": 0, "uncertain_effect_count": 0},
    {"claim_count": 1, "receipt_count": 0, "uncertain_effect_count": 1},
])
def test_structured_input_handler_transient_failure_preserves_exact_repair_owner(
    tmp_path, summary,
):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    service.run([{
        "name": "subscription_video",
        "run": lambda: {
            "status": "waiting",
            "claim_receipt_summary": summary,
            "waiting_items": [{
                "identity": "video-1",
                "version_key": "version-1",
                "stage": "waiting_semantic_input",
                "evidence_sha256": "b" * 64,
            }],
        },
    }])
    clock.value = datetime.fromisoformat("2026-08-08T08:30:00+08:00")

    def broken_handler(progress):
        assert progress.item_identity == "video-1"
        raise TransientSourceError(
            "source unavailable", category="source_error",
            code="source_temporarily_unavailable", stage="source_run",
        )

    result = service.run([{
        "name": "subscription_video",
        "run": lambda: (_ for _ in ()).throw(AssertionError("full sweep replay")),
        "structured_input": broken_handler,
    }])

    source = result["source_results"][0]
    assert source["repair_required"] is True
    assert source["failure"]["category"] == "control_plane_handler_error"
    assert source["writer_progress"]["item_identity"] == "video-1"
    assert source["writer_progress"]["narrow_resume_surface"] == "subscription_video:video-1"
    assert source["handler_failure"]["code"] == "source_temporarily_unavailable"
    assert source["writer_progress"]["claim_receipt_summary"] == summary


def test_consumed_input_continuation_failure_keeps_latest_progress_counts(tmp_path):
    clock = Clock("2026-08-08T07:30:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    service.run([{
        "name": "subscription_video",
        "run": lambda: {"status": "waiting", "waiting_items": [{
            "identity": "video-1", "version_key": "version-1",
            "stage": "waiting_semantic_input", "evidence_sha256": "b" * 64,
        }]},
    }])
    clock.value = datetime.fromisoformat("2026-08-08T08:30:00+08:00")
    summary = {"claim_count": 1, "receipt_count": 1, "uncertain_effect_count": 0}

    def consumed(progress):
        following = WriterProgress.continue_(
            item_identity="video-1", completed_stage="semantic_input_consumed",
            next_stage="publication_readback", claim_receipt_summary=summary,
        )
        return {
            "outcome": {"status": "waiting", "writer_progress": following.to_dict()},
            "structured_input_receipt": {
                "event": "structured_input_consumed",
                "request_id": progress.details["request_id"],
                "request_schema_version": 1, "response_field": "bundle_path",
                "immutable_bindings_sha256": hashlib.sha256(json.dumps(
                    progress.details["immutable_bindings"], ensure_ascii=False,
                    sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest(),
                "request_sha256": "d" * 64, "response_sha256": "e" * 64,
            },
        }

    def broken_continuation(stage):
        assert stage == "publication_readback"
        raise TransientSourceError(
            "provider unavailable", category="source_error",
            code="readback_unavailable", stage="publication_readback",
        )

    result = service.run([{
        "name": "subscription_video", "run": lambda: None,
        "structured_input": consumed, "continue": broken_continuation,
    }])
    source = result["source_results"][0]
    assert source["failure"]["category"] == "source_error"
    assert source["failure"]["stage"] == "publication_readback"
    assert source["writer_progress"]["item_identity"] == "video-1"
    assert source["writer_progress"]["claim_receipt_summary"] == summary


def test_real_structured_input_receipt_binds_lv_evidence(
    tmp_path,
    monkeypatch,
):
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text('{"schema_version": 1}\n', encoding="utf-8")
    evidence_sha256 = "e" * 64
    progress = WriterProgress.structured_input(
        item_identity="lv-item-1",
        stage="waiting_semantic_input",
        request_kind="daily_analysis_input_required",
        request_id="request-1",
        request_schema_version=1,
        immutable_bindings={
            "identity": "lv-item-1",
            "version_key": "version-1",
            "evidence_sha256": evidence_sha256,
        },
        response_field="bundle_path",
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    )
    request = {
        "event": "daily_analysis_input_required",
        "identity": "lv-item-1",
        "version_key": "version-1",
        "evidence_sha256": evidence_sha256,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{bundle_path}\n"))

    result = kol_daily_script._consume_structured_input(
        progress,
        lambda: (
            kol_daily_script._read_agent_path(request, "bundle_path")
            and {"status": "no_update"}
        ),
    )

    receipt = result["structured_input_receipt"]
    assert result["outcome"] == {"status": "no_update"}
    assert receipt["request_id"] == "request-1"
    assert receipt["response_sha256"] == hashlib.sha256(
        bundle_path.read_bytes()
    ).hexdigest()


def test_structured_input_resume_receipts_prebuilt_validated_bundle(
    tmp_path,
    monkeypatch,
):
    artifact_dir = tmp_path / "artifact"
    artifact_dir.mkdir()
    bundle_path = artifact_dir / "validated_bundle.json"
    bundle_path.write_text('{"schema_version": 2}\n', encoding="utf-8")
    progress = WriterProgress.structured_input(
        item_identity="lv-item-1",
        stage="waiting_semantic_input",
        request_kind="daily_analysis_input_required",
        request_id="request-1",
        request_schema_version=1,
        immutable_bindings={
            "identity": "lv-item-1",
            "version_key": "version-1",
            "evidence_sha256": "e" * 64,
        },
        response_field="bundle_path",
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    )
    request = {
        "event": "daily_analysis_input_required",
        "identity": "lv-item-1",
        "version_key": "version-1",
        "evidence_sha256": "e" * 64,
        "artifact_dir": str(artifact_dir),
    }
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(""),
    )

    def reuse_prebuilt_bundle():
        reused = kol_daily_script._persisted_validated_bundle(request)
        assert reused == bundle_path.resolve()
        kol_daily_script._record_structured_input_consumption(
            request,
            field="bundle_path",
            path=reused,
        )
        return {"bundle_path": str(reused)}

    result = kol_daily_script._consume_structured_input(
        progress,
        reuse_prebuilt_bundle,
    )

    assert result["outcome"]["bundle_path"] == str(bundle_path.resolve())
    assert result["structured_input_receipt"]["response_sha256"] == (
        hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    )


def test_missing_agent_path_preserves_structured_input_request(
    tmp_path,
    monkeypatch,
):
    request = {
        "event": "daily_analysis_input_required",
        "handoff_id": "handoff-1",
    }
    missing_path = tmp_path / "missing.json"
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps({"bundle_path": str(missing_path)}) + "\n"),
    )

    with pytest.raises(SemanticInputUnavailable) as caught:
        kol_daily_script._read_agent_path(request, "bundle_path")

    assert caught.value.request == request
    assert caught.value.field == "bundle_path"


def test_invalid_post_run_schema_becomes_agent_owned_repair(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-08T07:30:00+08:00"),
    )

    result = service.run([{
        "name": "lv_text_image",
        "run": lambda: {"status": "invalid"},
    }])

    source = result["source_results"][0]
    assert source["repair_required"] is True
    assert source["writer_progress"]["ownership"] == "agent"
    assert source["failure"]["category"] == "schema_error"


def test_daily_status_preserves_specific_video_waiting_stage(tmp_path):
    clock = Clock("2026-07-27T10:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    calls = 0
    waiting_item = {
        "identity": "latest",
        "version_key": "version-2",
        "name": "底层逻辑7月29日.mp4",
        "author": "吕晓彤",
        "status": "waiting_cloud_transfer_receipt",
        "stage": "cloud_transfer_confirmation",
        "trigger_attempt": 2,
        "trigger_attempt_maximum": 2,
        "next_poll_not_before": "2026-07-27T10:30:00+08:00",
        "reconciliation_status": "exact_private_copy_absent",
    }

    def waiting():
        nonlocal calls
        calls += 1
        return {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [waiting_item],
        }

    result = service.run([
        {
            "name": "subscription_video",
            "priority": 20,
            "run": waiting,
        }
    ])

    assert result["health"] == "waiting"
    assert result["source_results"][0]["waiting_items"] == [waiting_item]
    waiting_state = service.status()["last_sweep"]["source_states"][0]
    assert waiting_state["name"] == "subscription_video"
    assert waiting_state["status"] == "waiting"
    assert waiting_state["waiting_count"] == 1
    assert waiting_state["waiting_items"] == [waiting_item]
    assert WriterProgress.from_dict(
        waiting_state["writer_progress"]
    ).status == "wait_until"
    progress = next(
        row["progress"] for row in service.events()
        if row["event"] == "source_progressed"
    )
    assert progress["status"] == "wait_until"
    assert progress["next_action"] == "resume_after_deadline"
    assert progress["attempt_budget"] == {"attempted": 2, "maximum": 2}

    clock.value = datetime.fromisoformat("2026-07-27T10:15:00+08:00")
    service.run([{"name": "subscription_video", "run": waiting}])
    assert calls == 1

    clock.value = datetime.fromisoformat("2026-07-27T10:30:00+08:00")
    service.run([{"name": "subscription_video", "run": waiting}])
    assert calls == 2


@pytest.mark.parametrize("claim_binding", ["matching", "missing", "changed"])
def test_video_provider_wait_preserves_failure_for_progress_projection(
    tmp_path,
    monkeypatch,
    claim_binding,
):
    identity = "a" * 64
    version = "b" * 64
    item = {
        "identity": identity,
        "version_key": version,
        "name": "9月7日.mp4",
        "author": "吕晓彤",
    }

    class FakeVideoService:
        def __init__(self, *_args, **_kwargs):
            pass

        @staticmethod
        def pending_items():
            return [item]

        @staticmethod
        def advance_item(_item, **_kwargs):
            return {
                "event": "subscription_video_episode_pending",
                "status": "waiting_cloud_transfer_receipt",
                "stage": "cloud_transfer_confirmation",
                "next_poll_not_before": "2026-08-08T11:00:00+08:00",
                "reconciliation_status": "exact_private_copy_absent",
                "trigger_attempt": 2,
                "trigger_attempt_maximum": 2,
                "claim_id": "d" * 64,
                "side_effect_uncertain": True,
            }

    monkeypatch.setattr(
        kol_daily_script,
        "SubscriptionVideoService",
        FakeVideoService,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        video_output_dir=tmp_path / "videos",
        config=tmp_path / "config.yaml",
        lv_session="lv",
        private_session="private",
        enrichment_session="enrichment",
        opencli_profile="work",
    )

    claim_path = runtime.args.video_output_dir / "claims" / f"lv_transfer_{version}.json"
    claim_path.parent.mkdir(parents=True)
    if claim_binding != "missing":
        claim_path.write_text(json.dumps({
            "claim_id": ("e" if claim_binding == "changed" else "d") * 64,
            "source_identity": identity,
            "source_version_key": version,
        }))

    if claim_binding != "matching":
        with pytest.raises(DailyError, match="wait claim binding changed"):
            runtime.videos(only_identity=identity, refresh_listing=False)
        return

    result = runtime.videos(
        only_identity=identity,
        refresh_listing=False,
    )
    waiting_item = result["waiting_items"][0]

    assert waiting_item["category"] == "provider_wait"
    assert waiting_item["code"] == "waiting_cloud_transfer_receipt"
    assert waiting_item["failure"] == {
        "category": "provider_wait",
        "code": "waiting_cloud_transfer_receipt",
        "stage": "cloud_transfer_confirmation",
        "retryable": True,
    }
    progress = normalize_source_result(
        "subscription_video",
        result,
        failure_revision="c" * 40,
        provider_contract_version="xiaocao_writer_v1",
    )
    assert progress.status == "wait_until"
    assert progress.details["category"] == "provider_wait"
    assert progress.details["attempt_budget"] == {"attempted": 2, "maximum": 2}
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 1,
    }


def test_daily_resume_wait_runs_only_exact_due_source(tmp_path):
    clock = Clock("2026-07-27T10:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    broad_calls = 0
    narrow_surfaces: list[str] = []

    def waiting():
        nonlocal broad_calls
        broad_calls += 1
        return {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [{
                "identity": "latest-video",
                "version_key": "version-2",
                "stage": "cloud_transfer_confirmation",
                "trigger_attempt": 1,
                "next_poll_not_before": "2026-07-27T10:30:00+08:00",
            }],
        }

    def narrow(surface: str):
        narrow_surfaces.append(surface)
        return {"status": "no_update"}

    source = {
        "name": "subscription_video",
        "priority": 20,
        "run": waiting,
        "narrow_resume": narrow,
    }
    service.run([source])

    clock.value = datetime.fromisoformat("2026-07-27T10:29:59+08:00")
    with pytest.raises(DailyError, match="deadline has not elapsed"):
        service.resume_wait(source, item_identity="latest-video")
    assert broad_calls == 1
    assert narrow_surfaces == []

    clock.value = datetime.fromisoformat("2026-07-27T10:30:00+08:00")
    result = service.resume_wait(source, item_identity="latest-video")

    assert broad_calls == 1
    assert narrow_surfaces == ["subscription_video:latest-video"]
    assert result["source_result"]["status"] == "no_update"
    assert result["source_result"]["writer_progress"]["status"] == "terminal"
    assert service.status()["last_sweep"]["source_states"][0][
        "writer_progress"
    ]["status"] == "terminal"
    assert sum(
        row["event"] == "runner_started" for row in service.events()
    ) == 1


def test_daily_resume_wait_projects_each_identity_when_source_has_multiple_waits(
    tmp_path,
):
    clock = Clock("2026-07-27T10:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    narrow_surfaces: list[str] = []
    waiting_items = [
        {
            "identity": "video-one",
            "version_key": "version-one",
            "stage": "cloud_transfer_confirmation",
            "trigger_attempt": 1,
            "next_poll_not_before": "2026-07-27T10:01:00+08:00",
        },
        {
            "identity": "video-two",
            "version_key": "version-two",
            "stage": "cloud_transfer_confirmation",
            "trigger_attempt": 1,
            "next_poll_not_before": "2026-07-27T10:02:00+08:00",
        },
    ]

    def waiting():
        return {
            "status": "waiting",
            "waiting_count": len(waiting_items),
            "waiting_items": waiting_items,
        }

    def narrow(surface: str):
        narrow_surfaces.append(surface)
        return {"status": "no_update"}

    source = {
        "name": "subscription_video",
        "priority": 20,
        "run": waiting,
        "narrow_resume": narrow,
    }
    service.run([source])

    clock.value = datetime.fromisoformat("2026-07-27T10:02:00+08:00")
    second = service.resume_wait(source, item_identity="video-two")

    assert narrow_surfaces == ["subscription_video:video-two"]
    assert second["source_result"]["writer_progress"]["status"] == "terminal"
    state = service.status()["last_sweep"]["source_states"][0]
    assert state["status"] == "waiting"
    assert state["waiting_items"] == [waiting_items[0]]

    clock.value = datetime.fromisoformat("2026-07-27T10:03:00+08:00")
    first = service.resume_wait(source, item_identity="video-one")

    assert narrow_surfaces == [
        "subscription_video:video-two",
        "subscription_video:video-one",
    ]
    assert first["source_result"]["writer_progress"]["status"] == "terminal"
    assert service.status()["last_sweep"]["health"] == "healthy"


def test_daily_source_repair_keeps_unchanged_blocker_notification_dedup(tmp_path):
    clock = Clock("2026-10-29T17:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    notices = []

    def blocked():
        raise UserActionBlocker("lv-cloud-transfer-not-materialized", "保留原转存对账边界")

    source = {"name": "subscription_video", "priority": 20, "run": blocked}
    sender = lambda title, body: notices.append((title, body))
    service.run([source], blocker_sender=sender)

    def broken():
        raise FileNotFoundError("npx")

    clock.value = datetime.fromisoformat("2026-10-29T18:00:00+08:00")
    repaired = service.run([{**source, "run": broken}], blocker_sender=sender)
    assert repaired["source_results"][0]["writer_progress"]["status"] == "repair_required"
    assert not any(row["event"] == "blocker_cleared" for row in service.events())
    assert service.notify_user_action(
        source="subscription_video", blocker_key="lv-cloud-transfer-not-materialized",
        action="保留原转存对账边界", blocker_sender=sender,
    ) is False
    assert len(notices) == 1


def test_daily_resume_user_action_runs_only_exact_blocked_source(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-15T17:00:00+08:00"),
    )
    broad_calls = 0
    narrow_surfaces: list[str] = []

    def blocked():
        nonlocal broad_calls
        broad_calls += 1
        raise UserActionBlocker(
            "subscription_video-opencli-login",
            "请重新登录百度网盘",
        )

    def narrow(surface: str):
        narrow_surfaces.append(surface)
        return {"status": "no_update"}

    source = {
        "name": "subscription_video",
        "priority": 20,
        "run": blocked,
        "narrow_resume": narrow,
    }
    first = service.run([source], blocker_sender=lambda _title, _body: None)

    assert first["source_results"][0]["writer_progress"]["status"] == (
        "user_action_required"
    )
    result = service.resume_user_action(
        source,
        item_identity="subscription_video:source",
    )

    assert broad_calls == 1
    assert narrow_surfaces == ["subscription_video:source"]
    assert result["source_result"]["status"] == "no_update"
    assert result["source_result"]["writer_progress"]["status"] == "terminal"
    assert service.status()["last_sweep"]["source_states"][0][
        "writer_progress"
    ]["status"] == "terminal"
    assert sum(
        row["event"] == "runner_started" for row in service.events()
    ) == 1
    assert any(
        row["event"] == "blocker_cleared" for row in service.events()
    )


@pytest.mark.parametrize("receipt_identity,receipt_version,observed", [
    ("video-1", "version-1", "completed"),
    ("other-video", "version-1", "completed"),
    ("video-1", "other-version", "completed"),
    ("video-1", "version-1", "absent"),
])
def test_reconciled_transfer_resumes_exact_unfinished_item(
    tmp_path, receipt_identity, receipt_version, observed,
):
    service = DailyCoordinator(
        tmp_path / "daily", now=Clock("2026-10-20T18:00:00+08:00"),
    )
    blocker = UserActionBlocker(
        "lv-cloud-transfer-not-materialized", "转存结果未确认",
        waiting_items=[{
            "identity": "subscription_video:source",
            "stage": "cloud_transfer_confirmation",
            "user_action_required": True,
            "blocked_items": [{"identity": "video-1", "version_key": "version-1"}],
        }],
    )
    service.run([{
        "name": "subscription_video",
        "run": lambda: (_ for _ in ()).throw(blocker),
    }], blocker_sender=lambda *_args: None)
    claim = f"lv_transfer:{receipt_version}:claim-1"
    with service._locked():
        service._append(
            "source_progressed", source="subscription_video",
            progress=WriterProgress.wait_until(
                item_identity="video-1", category="provider_wait",
                code="waiting_cloud_transfer_receipt", stage="cloud_transfer_confirmation",
                deadline="2026-08-01T00:00:00Z",
                attempt_budget={"attempted": 2, "maximum": 3},
                claim_receipt_summary={"claim_count": 0, "receipt_count": 0, "uncertain_effect_count": 0},
            ).to_dict(),
        )
        service._append(
            "source_reconciliation_resume_started", source="subscription_video",
            item_identity=receipt_identity, claim_identity=claim,
        )
        service._append(
            "side_effect_reconciled", source="subscription_video",
            claim_identity=claim, external_business_effects_replayed=False,
        )
        terminal = normalize_source_result(
            "subscription_video", {"status": "no_update"},
            failure_revision="a" * 40, provider_contract_version="xiaocao_writer_v1",
        )
        service._append("source_progressed", source="subscription_video", progress=terminal.to_dict())
        service._append(
            "source_completed", source="subscription_video", result={
                "status": "no_update", "writer_progress": terminal.to_dict(),
                "authoritative_readback": {
                    "claim_identity": claim, "effect_observed": observed,
                    "receipt_sha256": "a" * 64,
                },
            },
        )
    surfaces = []
    source = {
        "name": "subscription_video",
        "narrow_resume": lambda surface: surfaces.append(surface) or {"status": "no_update"},
    }
    valid = (receipt_identity, receipt_version, observed) == ("video-1", "version-1", "completed")
    if valid:
        service.resume_user_action(source, item_identity="video-1")
        assert surfaces == ["subscription_video:video-1"]
        with pytest.raises(DailyError):
            service.resume_user_action(source, item_identity="video-1")
        assert len(surfaces) == 1
    else:
        with pytest.raises(DailyError):
            service.resume_user_action(source, item_identity="video-1")
        assert surfaces == []
    assert sum(row["event"] == "runner_started" for row in service.events()) == 1


def test_user_blocker_preserves_concrete_items_and_claim_summary(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-15T17:00:00+08:00"),
    )
    blocked_items = [{
        "identity": "video-1",
        "version_key": "version-1",
        "name": "8月27日.mp4",
        "stage": "cloud_transfer_confirmation",
        "blocker_key": "lv-cloud-transfer-not-materialized",
        "reconciliation_status": (
            "exact_private_copy_absent_after_bounded_retry"
        ),
        "side_effect_uncertain": True,
    }]
    blocker = UserActionBlocker(
        "lv-cloud-transfer-not-materialized",
        "请处理吕晓彤视频转存",
        waiting_items=[{
            "identity": "subscription_video:source",
            "stage": "cloud_transfer_confirmation",
            "user_action_required": True,
            "blocked_items": blocked_items,
        }],
        claim_receipt_summary={
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 1,
        },
    )

    result = service.run(
        [{
            "name": "subscription_video",
            "run": lambda: (_ for _ in ()).throw(blocker),
        }],
        blocker_sender=lambda _title, _body: None,
    )

    source = result["source_results"][0]
    assert source["waiting_count"] == 1
    assert source["waiting_items"][0]["blocked_items"] == blocked_items
    progress = WriterProgress.from_dict(source["writer_progress"])
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 1,
    }


def test_source_effect_readback_recovers_exact_active_progress(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-11T08:40:00+08:00"),
    )
    service.run([{
        "name": "subscription_video",
        "run": lambda: {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [{
                "identity": "video-1",
                "version_key": "version-1",
                "stage": "cloud_transfer_reconciliation",
                "failure": {
                    "category": "uncertain_state",
                    "code": "transfer_receipt_reconciliation_required",
                    "stage": "cloud_transfer_reconciliation",
                    "retryable": False,
                },
                "effect_kind": "cloud_transfer",
                "claim_identity": "lv_transfer:version-1:claim-1",
                "readback_operation": "read_lv_transfer_claim_receipt",
            }],
        },
    }])

    progress = kol_daily_script._source_effect_reconciliation_progress(
        service,
        "subscription_video",
        "video-1",
    )

    assert progress.status == "reconcile_required"
    assert progress.item_identity == "video-1"
    assert progress.details["readback_operation"] == (
        "read_lv_transfer_claim_receipt"
    )
    with pytest.raises(DailyError, match="target is not active"):
        kol_daily_script._source_effect_reconciliation_progress(
            service,
            "subscription_video",
            "other-video",
        )


@pytest.mark.parametrize("observer_present", [False, True])
def test_blocked_video_readback_survives_another_objects_terminal_summary(
    tmp_path, monkeypatch, observer_present,
):
    video_output = tmp_path / "videos"
    claim_path = video_output / "claims/lv_transfer_version-1.json"
    claim_path.parent.mkdir(parents=True)
    claim = {"claim_id": "claim-2", "source_identity": "video-1",
             "source_version_key": "version-1", "status": "blocked",
             "blocker_key": "lv-cloud-transfer-not-materialized",
             "provider_outcome": "unobserved"}
    if observer_present:
        claim.update(provider_request_observed=False, provider_response_observed=False)
    claim_path.write_text(json.dumps(claim))
    before = claim_path.read_bytes()
    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService",
                        lambda *_args, **_kwargs: SimpleNamespace(
                            pending_items=lambda: [{"identity": "video-1", "version_key": "version-1"}],
                        ))
    runtime = object.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(video_output_dir=video_output, config=tmp_path / "config.yaml")
    service = SimpleNamespace(status=lambda: {"last_sweep": {"source_states": [{
        "name": "subscription_video", "writer_progress": WriterProgress.terminal(
            item_identity="video-2", stage="source_run", content_terminal="no_update",
            gray_report_terminal="not_created", reminder_terminal="not_created",
            book_terminal="not_created", knowledge_terminal="not_created",
            ack_status="not_applicable", new_external_effect_count=0, claim_receipt_summary={
                "claim_count": 0, "receipt_count": 0, "uncertain_effect_count": 0,
            },
        ).to_dict(),
    }]}})
    progress = kol_daily_script._source_effect_reconciliation_progress(
        service, "subscription_video", "video-1", runtime=runtime,
    )
    assert progress.item_identity == "video-1"
    assert progress.status == "reconcile_required"
    assert progress.details["claim_identity"] == "lv_transfer:version-1:claim-2"
    assert claim_path.read_bytes() == before
    with pytest.raises(DailyError, match="not one exact pending"):
        kol_daily_script._source_effect_reconciliation_progress(
            service, "subscription_video", "unknown-video", runtime=runtime,
        )


@pytest.mark.parametrize("exhausted", [False, True])
def test_video_exact_continuations_skip_historical_source_listing(
    tmp_path,
    monkeypatch,
    exhausted,
):
    identity = "video-1"
    version = "version-1"
    video_output = tmp_path / "videos"
    claim_path = video_output / "claims" / f"lv_transfer_{version}.json"
    claim_path.parent.mkdir(parents=True)
    claim_path.write_text(
        json.dumps({
            "claim_id": "claim-1",
            "source_identity": identity,
            "source_version_key": version,
        }),
        encoding="utf-8",
    )
    item = {"identity": identity, "version_key": version,
            "source": kol_daily_script.LV_SOURCE, "media_type": "video"}
    observed: dict[str, object] = {}

    class FakeVideoService:
        def __init__(self, output_dir, *, config_path):
            assert output_dir == video_output
            observed["config_path"] = config_path

        @staticmethod
        def pending_items():
            return [item]

        @staticmethod
        def transfer_lv_video(_item, **kwargs):
            assert _item == item
            assert kwargs["readback_only"] is True
            observed["readback"] = True
            return {
                "status": "waiting_cloud_transfer_receipt",
                "reconciliation_status": "exact_private_copy_absent",
            }

        @staticmethod
        def record_lv_transfer_absence_reconciliation(
            _item,
            *,
            claim_id,
            readback_evidence_sha256,
        ):
            observed["absence"] = (
                _item,
                claim_id,
                readback_evidence_sha256,
            )
            if exhausted:
                claim = json.loads(claim_path.read_text())
                claim.update({"status": "blocked", "provider_outcome": "unobserved",
                              "side_effect_uncertain": True,
                              "blocker_key": "lv-cloud-transfer-not-materialized",
                              "trigger_attempt": 2, "trigger_attempt_maximum": 2})
                claim_path.write_text(json.dumps(claim))
                return claim
            return {"status": "reconciled_absent"}

    monkeypatch.setattr(
        kol_daily_script,
        "SubscriptionVideoService",
        FakeVideoService,
    )
    runtime = object.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        video_output_dir=video_output,
        config=tmp_path / "config.yaml",
        lv_session="lv",
        private_session="private",
        opencli_profile="work",
        repair_revision="a" * 40,
    )
    runtime._lv_listing_for_sweep = lambda: pytest.fail(
        "exact readback must not traverse historical source folders"
    )
    progress = WriterProgress.reconcile_required(
        item_identity=identity,
        stage="cloud_transfer_reconciliation",
        effect_kind="cloud_transfer",
        claim_identity=f"lv_transfer:{version}:claim-1",
        readback_operation="read_lv_transfer_claim_receipt",
        claim_receipt_summary={
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 1,
        },
    )

    wrapped = runtime.videos_reconcile(progress)

    assert observed["readback"] is True
    assert observed["absence"][0] == item
    assert wrapped["outcome"]["authoritative_readback"][
        "effect_observed"
    ] == "absent"
    if exhausted:
        following = WriterProgress.from_dict(wrapped["outcome"]["writer_progress"])
        assert following.status == "user_action_required"
        assert following.item_identity == identity
        assert following.details["claim_receipt_summary"]["uncertain_effect_count"] == 1

    runtime.videos = lambda **kwargs: kwargs
    assert runtime.videos_narrow_resume(
        f"subscription_video:{identity}"
    ) == {
        "only_identity": identity,
        "refresh_listing": False,
        "observability_repair_revision": "a" * 40,
    }


def _low_density_event() -> dict:
    return {
        "kind": "source_event",
        "event_id": "lv-image-20260727",
        "author": "吕晓彤",
        "content_value": {
            "status": "low_density",
            "reason": "只有无作者归属的群聊情绪，没有投资决策主张。",
        },
        "gray_report": {"status": "not_created"},
        "alert": {"status": "not_created"},
        "book_kol_us": {
            "status": "no_trade",
            "book": "KOL-US",
            "paper_only": True,
            "reason": "没有可执行且可归属的美股主张。",
        },
        "knowledge_effect": {
            "status": "no_reusable_knowledge",
            "reason": "没有新增的可复用知识。",
        },
        "coordinator_source_video_bytes": 0,
    }


def _write_lv_terminal_fixture(
    tmp_path: Path,
    *,
    identity: str = "lv-image-20260727",
    version: str = "a" * 64,
) -> tuple[Path, dict]:
    output_dir = tmp_path / "lv"
    artifact_dir = output_dir / "artifacts" / version
    artifact_dir.mkdir(parents=True)
    terminal = {
        **_low_density_event(),
        "event_id": identity,
        "source_binding": {
            "source_identity": identity,
            "publication_version": version,
        },
    }
    result = {
        "status": "completed",
        "items": [{
            "decision_status": "no_actionable_signal",
            "reader_insight": {"status": "none"},
            "notification": {
                "status": "suppressed",
                "reason": "没有新增信息。",
            },
            "book_kol_us": terminal["book_kol_us"],
            "content_value": terminal["content_value"],
            "daily_terminal": terminal,
        }],
    }
    result_path = artifact_dir / "decision_result.json"
    result_path.write_text(
        json.dumps(result, ensure_ascii=False),
        encoding="utf-8",
    )
    result_sha256 = hashlib.sha256(result_path.read_bytes()).hexdigest()
    (artifact_dir / "decision_state.json").write_text(
        json.dumps({
            "status": "decided",
            "identity": identity,
            "version_key": version,
            "decision_result_path": str(result_path.resolve()),
            "decision_result_sha256": result_sha256,
        }),
        encoding="utf-8",
    )
    return output_dir, terminal


def test_lv_terminal_reconciliation_is_exact_and_read_only(tmp_path):
    identity = "lv-image-20260727"
    version = "a" * 64
    output_dir, terminal = _write_lv_terminal_fixture(
        tmp_path,
        identity=identity,
        version=version,
    )
    item = {"identity": identity, "version_key": version}
    runtime = object.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(lv_output_dir=output_dir)
    runtime._lv_service_for_sweep = lambda: SimpleNamespace(
        status=lambda: {"items": {identity: item}},
    )
    runtime.publications = SimpleNamespace(
        status=lambda _key: pytest.fail(
            "low-density terminal must not read or replay publication"
        ),
    )

    progress, reconcile = kol_daily_script._source_cli_terminal_binding(
        runtime,
        "lv_text_image",
        identity,
    )
    wrapped = reconcile(progress)

    assert progress.status == "reconcile_required"
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 0,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }
    assert wrapped["outcome"]["terminal_event"] == terminal
    assert wrapped["outcome"]["authoritative_readback"] == {
        "decision_result_sha256": hashlib.sha256(
            (
                output_dir
                / "artifacts"
                / version
                / "decision_result.json"
            ).read_bytes()
        ).hexdigest(),
        "publication_receipt_id": "",
        "book_terminal": "no_trade",
        "knowledge_terminal": "no_reusable_knowledge",
        "external_business_effects_replayed": False,
    }
    assert wrapped["reconciliation_receipt"][
        "external_business_effects_replayed"
    ] is False


def test_lv_promoted_terminal_reads_existing_publication(tmp_path, monkeypatch):
    identity = "exact-promoted-pdf"
    terminal = _promoted_event(event_id=identity, tier="report_only")
    monkeypatch.setattr(kol_daily_script, "_lv_text_image_terminal_decision",
                        lambda _runtime, exact: {"terminal": terminal, "result_sha256": "a" * 64}
                        if exact == identity else pytest.fail("changed identity"))
    runtime = object.__new__(DailyRuntime)
    observed = []
    runtime.publications = SimpleNamespace(status=lambda key: (
        observed.append(key) or {"completed": True, "publish_receipt": {
            "detailUrl": terminal["gray_report"]["detail_url"],
            "idempotencyKey": "existing-publish-receipt",
        }}
    ))
    progress = kol_daily_script._lv_text_image_terminal_progress(runtime, identity)

    wrapped = runtime.lv_terminal_reconcile(progress)

    assert observed == [publication_id_for_source(adapter="lv_text_image", source_identity=identity)]
    assert wrapped["outcome"]["authoritative_readback"]["publication_receipt_id"] == "existing-publish-receipt"
    assert wrapped["outcome"]["authoritative_readback"]["external_business_effects_replayed"] is False


def test_lv_terminal_reconciliation_rejects_changed_result(tmp_path):
    identity = "lv-image-20260727"
    version = "a" * 64
    output_dir, _terminal = _write_lv_terminal_fixture(
        tmp_path,
        identity=identity,
        version=version,
    )
    result_path = output_dir / "artifacts" / version / "decision_result.json"
    result_path.write_text("{}", encoding="utf-8")
    runtime = SimpleNamespace(
        args=SimpleNamespace(lv_output_dir=output_dir),
        _lv_service_for_sweep=lambda: SimpleNamespace(
            status=lambda: {
                "items": {
                    identity: {
                        "identity": identity,
                        "version_key": version,
                    },
                },
            },
        ),
    )

    with pytest.raises(DailyError, match="receipt is incomplete"):
        kol_daily_script._lv_text_image_terminal_progress(runtime, identity)


def _promoted_event(*, event_id: str, tier: str) -> dict:
    report_url = f"https://reader.example/kol/{event_id}"
    alert = (
        {
            "status": "delivered",
            "receipt": f"wecom://{event_id}",
            "all_recipients": True,
            "stable_report_url": report_url,
            "stable_link_count": 1,
            "terminal_order": 2,
        }
        if tier == "alert_eligible"
        else {
            "status": "not_eligible",
            "reason": "历史方法论复核，没有当前行动触发。",
            "terminal_order": 2,
        }
    )
    return {
        "kind": "source_event",
        "event_id": event_id,
        "author": "小草",
        "content_value": {
            "status": "promoted",
            "tier": tier,
            "reason": "存在可归属且影响投资决策的完整判断。",
        },
        "gray_report": {
            "status": "published",
            "detail_url": report_url,
            "receipt": f"lianghui://{event_id}",
            "terminal_order": 1,
        },
        "alert": alert,
        "book_kol_us": {
            "status": "no_trade",
            "book": "KOL-US",
            "paper_only": True,
            "reason": "本场只讨论 A 股。",
            "terminal_order": 3,
        },
        "coordinator_source_video_bytes": 0,
    }


def test_content_value_routes_low_report_only_and_alert_event_independently(
    tmp_path,
):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-07-27T08:00:00+08:00"),
    )
    events = [
        _low_density_event(),
        _promoted_event(event_id="xiaocao-report-only", tier="report_only"),
        _promoted_event(event_id="xiaocao-alert", tier="alert_eligible"),
    ]

    result = service.run(
        [{
            "name": "accepted-sources",
            "priority": 10,
            "run": lambda: {"status": "completed", "events": events},
        }]
    )
    audit = service.audit()

    assert result["silent"] is False
    assert audit["content_value_counts"] == {
        "low_density": 1,
        "promoted": 2,
    }
    assert audit["promoted_tier_counts"] == {
        "alert_eligible": 1,
        "report_only": 1,
    }
    assert audit["gray_report_count"] == 2
    assert audit["reminder_count"] == 1
    assert audit["book_trade_count"] == 0
    assert audit["event_ids"] == [
        "lv-image-20260727",
        "xiaocao-report-only",
        "xiaocao-alert",
    ]


def test_durable_report_only_terminal_has_zero_book_effect(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-07-27T08:00:00+08:00"),
    )
    event = _promoted_event(event_id="lv-durable-report", tier="report_only")
    event["claim_semantic_routing"] = {
        "content_product": "underlying_logic",
        "current_decision_claim_ids": [],
        "durable_knowledge_claim_ids": ["lv-method"],
    }
    event["book_kol_us"] = {
        "status": "not_created",
        "book": "KOL-US",
        "paper_only": True,
        "reason": "durable-only knowledge creates no Book entry",
        "terminal_order": 3,
    }

    result = service.run(
        [{
            "name": "lv-durable",
            "priority": 10,
            "run": lambda: {"status": "completed", "events": [event]},
        }]
    )
    audit = service.audit()

    assert result["health"] == "healthy"
    assert audit["gray_report_count"] == 1
    assert audit["reminder_count"] == 0
    assert audit["book_trade_count"] == 0


def test_promoted_event_fails_closed_when_book_precedes_gray_report(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-07-27T09:00:00+08:00"),
    )
    event = _promoted_event(event_id="wrong-order", tier="alert_eligible")
    event["book_kol_us"]["terminal_order"] = 0

    result = service.run(
        [{
            "name": "source",
            "run": lambda: {"status": "completed", "events": [event]},
        }]
    )

    source = result["source_results"][0]
    assert source["repair_required"] is True
    assert source["failure"]["category"] == "schema_error"
    assert source["failure"]["stage"] == "source_result_validation"


class _Book:
    account = {"book": "KOL-US", "paper_only": True}


class _DelegatePipeline:
    def __init__(self, order: list[str]):
        self.book = _Book()
        self.order = order
        self.claimed_content_sha256 = None

    def process(self, bundle):
        self.order.append("book")
        item = dict(bundle["items"][0])
        item["notification"] = {
            "idempotency_key": "notify-event",
            "status": "pending",
        }
        item["book_kol_us"] = {
            "status": "no_trade",
            "book": "KOL-US",
            "paper_only": True,
            "reason": "本场只讨论 A 股。",
        }
        return {
            "status": "completed",
            "items": [item],
            "cross_source": {"agreements": [], "conflicts": []},
        }

    def deliver_wechat(self, result, *, sender, message_builder=None):
        self.order.append("alert")
        assert message_builder is not None
        title, body = message_builder(
            result["items"][0],
            result["cross_source"],
        )
        self.claimed_content_sha256 = hashlib.sha256(
            f"{title}\n{body}".encode()
        ).hexdigest()[:16]
        response = sender(title, body)
        assert response == {"wecom": "ok"}
        result["items"][0]["notification"].update(
            {"status": "delivered", "receipt": "wecom://notify-event"}
        )
        return {"status": "delivered"}


class _PublicationClient:
    def __init__(self, order: list[str]):
        self.order = order
        self.receipts: dict[str, dict] = {}
        self.records: dict[str, dict] = {}
        self.current: dict = {}

    def call_tool(self, name, arguments):
        if name == "get_kol_record":
            return self.current
        if name == "get_kol_write_status":
            receipt = self.receipts.get(arguments["idempotency_key"])
            if receipt is None:
                raise LiangHuiMcpError("missing", code="NOT_FOUND")
            return receipt
        if name == "put_kol_record":
            self.records[arguments["record_id"]] = arguments
            receipt = {
                "recordState": "staged",
                "idempotencyKey": arguments["idempotency_key"],
            }
            self.receipts[arguments["idempotency_key"]] = receipt
            return receipt
        if name == "publish_kol_report":
            self.current = {
                **self.records[arguments["report_id"]],
                "state": "published",
                "manifest": arguments["records"],
                "manifest_sha256": arguments["manifest_sha256"],
            }
            self.order.append("gray")
            receipt = {
                "recordState": "published",
                "idempotencyKey": arguments["idempotency_key"],
                "detailUrl": "https://reader.example/kol/report-first",
            }
            self.receipts[arguments["idempotency_key"]] = receipt
            return receipt
        raise AssertionError(name)


def _publication_bundle(tier: str = "alert_eligible") -> dict:
    return {
        "items": [{
            "author": "小草",
            "title": "早盘轮动与仓位边界",
            "published_at": "2026-07-27T09:30:00+08:00",
            "evidence_sha256": "a" * 64,
            "knowledge_status": "no_reusable_knowledge",
            "knowledge_reason": "本测试只验证事件发布顺序。",
            "content_value": {
                "status": "promoted",
                "tier": tier,
                "reason": "含当前市场姿态与仓位边界。",
                "alert_basis": ["market_posture", "position_boundary"],
            },
            "reader_insight": {
                "status": "useful",
                "summary": "轮动仍乱，趋势与断板都只用轻仓。",
                "boundary": "盘中判断需由价格与承接继续验证。",
            },
            "publication": {
                "summary": "轮动仍乱，趋势与断板都只用轻仓。",
                "report_body": (
                    "# 核心判断\n\n轮动仍乱，趋势与断板都只用轻仓。\n\n"
                    "## 风险边界\n\n盘中判断需由价格与承接继续验证。"
                ),
                "remaining_summary": "不机械按钟点交易，优先观察流动性与强弱。",
            },
            "longitudinal_projection": {
                "status": "none",
                "reason": "本测试只验证事件报告与提醒顺序，不建立长期观点。",
                "viewpoints": [],
            },
        }]
    }


def _projection_bundle() -> dict:
    bundle = _publication_bundle(tier="report_only")
    item = bundle["items"][0]
    item["claims"] = [{
        "claim_id": "light-position-boundary",
        "quote": "轮动仍乱，趋势与断板都只用轻仓。",
    }]
    item["longitudinal_projection"] = {
        "status": "promoted",
        "reason": "轻仓纪律有明确适用环境、期限和失效条件，可以持续复核。",
        "evaluated_at": "2026-07-27T10:05:00+08:00",
        "viewpoints": [{
            "local_thesis_id": "light-position-boundary",
            "subject": "弱轮动环境下的仓位边界",
            "stance": "市场轮动混乱时，趋势与断板机会都只适合轻仓试错。",
            "horizon": "当日及随后几个交易日",
            "reasoning": "方向持续性不足时，先控制单次错误对账户的影响。",
            "role": "仓位与风险控制",
            "triggers": ["市场仍缺少持续领涨方向时继续轻仓。"],
            "falsifiers": ["主线形成并出现连续放量承接时重新评估仓位。"],
            "uncertainties": ["需要后续盘面确认主线是否真正形成。"],
            "evidence_refs": [{
                "claim_id": "light-position-boundary",
                "excerpt": "轮动仍乱，趋势与断板都只用轻仓。",
            }],
            "evaluation": {
                "status": "uncertain",
                "basis": "观点来源明确，但随后数日的盘面持续性尚未验证。",
                "confidence": "中等",
                "uncertainties": ["缺少下一交易日的量价确认。"],
                "trading_applicability": {
                    "scope": "book_b_short_term",
                    "utility": "risk_constraint",
                    "priority": 5,
                    "valid_until": "2026-07-30T15:00:00Z",
                    "reason": "仓位边界会直接约束短线新增风险。",
                },
                "evidence": [
                    "/Users/example/output/live/paper_holdings.json"
                ],
            },
        }],
    }
    return bundle


@pytest.mark.parametrize("local_thesis_id", ["light-position-boundary", "t1"])
def test_publication_pipeline_creates_initial_viewpoint_and_evaluation(
    tmp_path, local_thesis_id,
):
    order: list[str] = []
    pipeline = DailyPublicationPipeline(
        _DelegatePipeline(order),
        ledger=PublicationLedger(tmp_path / "publication"),
        client=_PublicationClient(order),
        context=DailyPublicationContext(
            adapter="xiaocao_live",
            source_identity="live-with-viewpoint",
            publication_version="transcript-v1",
            kol_id="kol-xiaocao",
            source="小草直播",
            source_published_at="2026-07-27T09:30:00+08:00",
            media_types=("video",),
            source_parts=({
                "identity": "handoff-viewpoint",
                "version": "transcript-v1",
                "order": 1,
                "size": 0,
                "evidence_sha256": "a" * 64,
            },),
        ),
    )

    bundle = _projection_bundle()
    bundle["items"][0]["longitudinal_projection"]["viewpoints"][0]["local_thesis_id"] = local_thesis_id
    result = pipeline.process(bundle)

    assert result["status"] == "completed"
    publication_key = publication_id_for_source(
        adapter="xiaocao_live",
        source_identity="live-with-viewpoint",
    )
    records = pipeline.ledger.status(publication_key)["artifact"]["records"]
    report = next(row for row in records if row["kind"] == "report")
    viewpoint = next(row for row in records if row["kind"] == "viewpoint")
    evaluation = next(
        row for row in records if row["kind"] == "viewpoint_evaluation"
    )
    assert report["payload"]["viewpoint_ids"] == [viewpoint["record_id"]]
    assert viewpoint["payload"]["local_thesis_id"] == (
        publication_thesis_id(local_thesis_id)
    )
    assert evaluation["payload"]["viewpoint_id"] == viewpoint["record_id"]
    assert evaluation["payload"]["status"] == "uncertain"
    assert evaluation["payload"]["trading_applicability"]["utility"] == (
        "risk_constraint"
    )
    assert "evidence" not in evaluation["payload"]
    assert evaluation["created_at"] == "2026-07-27T02:05:00Z"
    assert order == ["gray", "book"]
    assert bundle["items"][0]["longitudinal_projection"]["viewpoints"][0]["local_thesis_id"] == local_thesis_id
    pipeline.process(bundle)
    assert order.count("gray") == 1


def test_promoted_event_requires_explicit_longitudinal_decision(tmp_path):
    bundle = _publication_bundle()
    del bundle["items"][0]["longitudinal_projection"]
    pipeline = DailyPublicationPipeline(
        _DelegatePipeline([]),
        ledger=PublicationLedger(tmp_path / "publication"),
        client=_PublicationClient([]),
        context=DailyPublicationContext(
            adapter="xiaocao_live",
            source_identity="missing-projection",
            publication_version="transcript-v1",
            kol_id="kol-xiaocao",
            source="小草直播",
            source_published_at="2026-07-27T09:30:00+08:00",
            media_types=("video",),
            source_parts=(),
        ),
    )

    with pytest.raises(DailyError, match="explicit longitudinal"):
        pipeline.process(bundle)


def test_publication_pipeline_publishes_before_book_and_one_link_reminder(
    tmp_path,
):
    order: list[str] = []
    sent: list[tuple[str, str]] = []
    delegate = _DelegatePipeline(order)
    pipeline = DailyPublicationPipeline(
        delegate,
        ledger=PublicationLedger(tmp_path / "publication"),
        client=_PublicationClient(order),
        context=DailyPublicationContext(
            adapter="xiaocao_live",
            source_identity="live-20260727-am",
            publication_version="transcript-v1",
            kol_id="kol-xiaocao",
            source="小草直播",
            source_published_at="2026-07-27T09:30:00+08:00",
            media_types=("video",),
            source_parts=({
                "identity": "handoff-1",
                "version": "transcript-v1",
                "order": 1,
                "size": 0,
                "evidence_sha256": "a" * 64,
            },),
        ),
    )

    bundle = _publication_bundle()
    bundle["items"][0]["title"] = (
        "20260802 大师班专场(晚18：00开播)-compressed.mp4"
    )
    bundle["items"][0]["reader_title"] = (
        "8月2日大师班专场：弱轮动下的周一剧本与10%试错纪律"
    )
    bundle["items"][0]["reader_reminder"] = {
        "title": "弱轮动下的周一剧本与10%试错纪律",
        "summary": "轮动仍乱，先观察开盘路径，条件满足也只轻仓试错。",
    }
    result = pipeline.process(bundle)
    delivery = pipeline.deliver_wechat(
        result,
        sender=lambda title, body: (
            sent.append((title, body)) or {"wecom": "ok"}
        ),
    )

    assert order == ["gray", "book", "alert"]
    assert delivery["status"] == "delivered"
    assert len(sent) == 1
    assert sent[0][0] == (
        "投资情报｜小草：弱轮动下的周一剧本与10%试错纪律"
    )
    assert sent[0][1].startswith(
        "轮动仍乱，先观察开盘路径，条件满足也只轻仓试错。"
    )
    assert sent[0][1].count("https://") == 1
    assert sent[0][1].endswith(
        "https://reader.example/kol/report-first"
    )
    assert delegate.claimed_content_sha256 == hashlib.sha256(
        f"{sent[0][0]}\n{sent[0][1]}".encode()
    ).hexdigest()[:16]
    terminal = result["items"][0]["daily_terminal"]
    assert terminal["source_binding"] == {
        "source_identity": "live-20260727-am",
        "publication_version": "transcript-v1",
    }
    assert terminal["gray_report"]["terminal_order"] == 1
    assert terminal["book_kol_us"]["terminal_order"] == 2
    assert terminal["alert"]["terminal_order"] == 3
    assert terminal["knowledge_effect"] == {
        "status": "no_reusable_knowledge",
        "reason": "本测试只验证事件发布顺序。",
    }
    publication_key = publication_id_for_source(
        adapter="xiaocao_live",
        source_identity="live-20260727-am",
    )
    prepared = pipeline.ledger.status(publication_key)
    assert prepared["artifact"]["records"][0]["payload"]["title"] == (
        "8月2日大师班专场：弱轮动下的周一剧本与10%试错纪律"
    )
    assert prepared["artifact"]["records"][0]["created_at"] == (
        "2026-07-27T01:30:00Z"
    )


@pytest.mark.parametrize(
    ("invalid_copy", "error"),
    [
        ("内部旧状态 COLD", "internal action label 'COLD'"),
        ("必呈观点均覆盖；短线计划为absent。", "extraction metadata"),
    ],
)
def test_completed_publication_resumes_without_rebuilding_changed_reader_copy(
    tmp_path, invalid_copy, error,
):
    order: list[str] = []
    ledger = PublicationLedger(tmp_path / "publication")
    client = _PublicationClient(order)
    context = DailyPublicationContext(
        adapter="xiaocao_live",
        source_identity="live-20260727-am",
        publication_version="transcript-v1",
        kol_id="kol-xiaocao",
        source="小草直播",
        source_published_at="2026-07-27T09:30:00+08:00",
        media_types=("video",),
        source_parts=({
            "identity": "handoff-1",
            "version": "transcript-v1",
            "order": 1,
            "size": 0,
            "evidence_sha256": "a" * 64,
        },),
    )
    first = DailyPublicationPipeline(
        _DelegatePipeline(order),
        ledger=ledger,
        client=client,
        context=context,
    )
    first.process(_publication_bundle())
    assert order == ["gray", "book"]
    publication_key = publication_id_for_source(
        adapter=context.adapter,
        source_identity=context.source_identity,
    )
    original_event_count = ledger.status(publication_key)["event_count"]
    changed = _publication_bundle()
    changed["items"][0]["publication"]["report_body"] += (
        "\n\n内部旧状态 COLD"
    )
    resumed = DailyPublicationPipeline(
        _DelegatePipeline(order),
        ledger=ledger,
        client=client,
        context=context,
    )

    result = resumed.process(changed)

    assert result["status"] == "completed"
    assert order == ["gray", "book", "book"]
    assert ledger.status(publication_key)["event_count"] == original_event_count
    invalid_reminder = _publication_bundle()
    invalid_reminder["items"][0]["publication"]["remaining_summary"] = invalid_copy
    blocked = DailyPublicationPipeline(
        _DelegatePipeline(order),
        ledger=ledger,
        client=client,
        context=context,
    )
    with pytest.raises(DailyError, match=error):
        blocked.process(invalid_reminder)
    assert order == ["gray", "book", "book"]


@pytest.mark.parametrize("change", ["version", "evidence", "projection", "evaluation"])
def test_completed_publication_cannot_complete_different_source_or_projection(
    tmp_path, monkeypatch, change,
):
    from dataclasses import replace

    order: list[str] = []
    ledger = PublicationLedger(tmp_path / "publication")
    client = _PublicationClient(order)
    context = DailyPublicationContext(
        adapter="lv_text_image",
        source_identity="same-provider-image",
        publication_version="preview-v1",
        kol_id="kol-lv-xiaotong",
        source="吕晓彤订阅",
        source_published_at="2026-07-27T09:30:00+08:00",
        media_types=("image",),
        source_parts=(),
    )
    original = _projection_bundle() if change == "evaluation" else _publication_bundle()
    DailyPublicationPipeline(
        _DelegatePipeline(order), ledger=ledger, client=client, context=context,
    ).process(original)
    key = publication_id_for_source(
        adapter=context.adapter, source_identity=context.source_identity,
    )
    event_count = ledger.status(key)["event_count"]
    bundle = _publication_bundle()
    if change == "version":
        context = replace(context, publication_version="preview-v2")
    elif change == "evidence":
        bundle["items"][0]["evidence_sha256"] = "b" * 64
    elif change == "evaluation":
        bundle = original
        state = ledger.status(key)
        state["artifact"]["records"] = [
            row for row in state["artifact"]["records"]
            if row["kind"] != "viewpoint_evaluation"
        ]
        monkeypatch.setattr(ledger, "status", lambda _key: state)
    else:
        bundle = _projection_bundle()
    pipeline = DailyPublicationPipeline(
        _DelegatePipeline(order), ledger=ledger, client=client, context=context,
    )

    with pytest.raises(DailyError, match="exact publication correction required"):
        pipeline.process(bundle)

    assert order == ["gray", "book"]
    assert ledger.status(key)["event_count"] == event_count


@pytest.mark.parametrize("change", ["different_report", "missing_evaluation"])
def test_publication_receipt_requires_authoritative_manifest_before_book(
    tmp_path, change,
):
    import copy
    from xiaocao.kol.publication import manifest_sha256, record_content_sha256

    class StaleReadbackClient(_PublicationClient):
        def call_tool(self, name, arguments):
            result = super().call_tool(name, arguments)
            if name != "get_kol_record":
                return result
            result = copy.deepcopy(result)
            if change == "different_report":
                result["payload"]["report_body"] = "Previously published report"
                result["content_sha256"] = record_content_sha256(result)
                result["manifest"][0]["content_sha256"] = result["content_sha256"]
            else:
                result["manifest"] = [
                    row for row in result["manifest"]
                    if row["kind"] != "viewpoint_evaluation"
                ]
            result["manifest_sha256"] = manifest_sha256(result["manifest"])
            return result

    order: list[str] = []
    ledger = PublicationLedger(tmp_path / "publication")
    pipeline = DailyPublicationPipeline(
        _DelegatePipeline(order), ledger=ledger, client=StaleReadbackClient(order),
        context=DailyPublicationContext(adapter="lv_text_image",source_identity="readback-bound",publication_version="v1",kol_id="kol-lv-xiaotong",source="吕晓彤",source_published_at="2026-09-28T09:30:00+08:00",media_types=("image",),source_parts=()),
    )
    with pytest.raises(DailyError, match="authoritative readback mismatched"):
        pipeline.process(_projection_bundle())
    assert order == ["gray"]


def test_video_publication_context_uses_request_time_and_evidence_hash():
    context = _video_publication_context(
        {
            "author": "吕晓彤",
            "identity": "latest-lv-video",
            "modified_at": 1785318030,
            "size": 5_217_837_384,
            "source": "baidu_subscription_share_browser",
            "version_key": "latest-lv-version",
        },
        {
            "publication_time": "2026-07-29T00:00:00+08:00",
            "evidence_sha256": "a" * 64,
        },
    )

    assert context.source_published_at == "2026-07-29T00:00:00+08:00"
    assert context.source_parts[0]["evidence_sha256"] == "a" * 64


def test_latest_lv_video_closes_only_on_bound_report_publication(tmp_path):
    video_output = tmp_path / "videos"
    video_output.mkdir()
    (video_output / "manifest.json").write_text(
        json.dumps({
            "items": {
                "latest": {
                    "author": "吕晓彤",
                    "identity": "latest-lv-video",
                    "media_type": "video",
                    "modified_at": 200,
                    "name": "底层逻辑7月29日.mp4",
                    "present": True,
                    "version_key": "latest-lv-version",
                    "work_eligible": False,
                },
            },
        }),
        encoding="utf-8",
    )
    order: list[str] = []
    pipeline = DailyPublicationPipeline(
        _DelegatePipeline(order),
        ledger=PublicationLedger(tmp_path / "publication"),
        client=_PublicationClient(order),
        context=DailyPublicationContext(
            adapter="subscription_video",
            source_identity="latest-lv-video",
            publication_version="latest-lv-version",
            kol_id="kol-lv-xiaotong",
            source="吕晓彤订阅",
            source_published_at="2026-07-29T17:40:30+08:00",
            media_types=("video",),
            source_parts=({
                "identity": "latest-lv-video",
                "version": "latest-lv-version",
                "order": 1,
                "size": 5_217_837_384,
                "evidence_sha256": "a" * 64,
            },),
        ),
    )

    result = pipeline.process(_publication_bundle())
    pipeline.deliver_wechat(
        result,
        sender=lambda _title, _body: {"wecom": "ok"},
    )
    terminal = result["items"][0]["daily_terminal"]
    goal = _latest_lv_video_goal(
        video_output,
        [{
            "event": "source_completed",
            "slot": "2026-07-30T12:00+08:00",
            "result": {"events": [terminal]},
        }],
    )

    assert order == ["gray", "book", "alert"]
    assert goal["status"] == "succeeded"
    assert goal["success"] is True
    assert goal["stage"] == "report_published"
    assert goal["report_receipt"]
    assert goal["report_url"] == (
        "https://reader.example/kol/report-first"
    )


def test_unhandled_source_fault_preserves_completed_source_and_requests_repair(
    tmp_path,
):
    clock = Clock("2026-07-27T10:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    calls = {"first": 0, "second": 0}

    def first():
        calls["first"] += 1
        return {"status": "completed", "events": [_low_density_event()]}

    def interrupted():
        calls["second"] += 1
        raise RuntimeError("forced interruption")

    first_result = service.run(
        [
            {"name": "first", "priority": 10, "run": first},
            {"name": "second", "priority": 20, "run": interrupted},
        ]
    )

    assert first_result["health"] == "degraded"
    assert first_result["source_results"][1]["repair_required"] is True

    result = service.run(
        [
            {"name": "first", "priority": 10, "run": first},
            {
                "name": "second",
                "priority": 20,
                "run": interrupted,
            },
        ]
    )

    assert calls == {"first": 1, "second": 1}
    assert result["status"] == "completed"
    assert result["source_results"][0]["resumed"] is True
    assert result["source_results"][1]["repair_required"] is True
    assert service.audit()["content_value_counts"]["low_density"] == 1
    assert service.audit()["interruption_count"] == 0


def test_user_blocker_notifies_once_until_state_changes(tmp_path):
    clock = Clock("2026-07-27T11:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    notices: list[tuple[str, str]] = []

    def blocked():
        raise UserActionBlocker(
            "lv-share-login",
            "请重新登录百度网盘并保持已授权分享页可访问。",
        )

    for hour in (11, 12):
        clock.value = datetime.fromisoformat(
            f"2026-07-27T{hour:02d}:00:00+08:00"
        )
        result = service.run(
            [{"name": "lv", "run": blocked}],
            blocker_sender=lambda title, body: notices.append((title, body)),
        )
        assert result["silent"] is True

    clock.value = datetime.fromisoformat("2026-07-27T13:00:00+08:00")

    def changed():
        raise UserActionBlocker(
            "lv-share-expired",
            "请更新吕晓彤唯一分享链接和提取码。",
        )

    service.run(
        [{"name": "lv", "run": changed}],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )
    clock.value = datetime.fromisoformat("2026-07-27T14:00:00+08:00")
    service.run([{"name": "lv", "run": lambda: {"status": "no_update"}}])
    clock.value = datetime.fromisoformat("2026-07-27T15:00:00+08:00")
    service.run(
        [{"name": "lv", "run": changed}],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )

    assert len(notices) == 3
    assert notices[0][1] == "请重新登录百度网盘并保持已授权分享页可访问。"
    assert notices[1][1] == "请更新吕晓彤唯一分享链接和提取码。"
    assert notices[2][1] == "请更新吕晓彤唯一分享链接和提取码。"
    assert service.audit()["operational_reminder_count"] == 3


def test_repair_resume_user_blocker_uses_same_deduplicated_notification_path(
    tmp_path,
):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-31T11:00:00+08:00"),
    )
    notices: list[tuple[str, str]] = []
    sender = lambda title, body: notices.append((title, body))
    action = (
        "请在本机微信小程序中完成当前小鹅通账号登录；不要把课程"
        "直播口令填入账号密码框。完成后保持目标可访问，系统会在"
        " 20 分钟内复核同一任务并继续。"
    )

    first = service.notify_user_action(
        source="xiaocao_wechat_live",
        blocker_key="xiaocao-wechat-live-xiaoetong-login",
        action=action,
        blocker_sender=sender,
    )
    second = service.notify_user_action(
        source="xiaocao_wechat_live",
        blocker_key="xiaocao-wechat-live-xiaoetong-login",
        action=action,
        blocker_sender=sender,
    )

    assert first is True
    assert second is False
    assert notices == [("KOL 日常运行需要你处理", action)]


def test_transient_source_failure_is_structured_and_does_not_notify(tmp_path):
    clock = Clock("2026-07-27T14:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    notices = []

    result = service.run(
        [{
            "name": "lucifer",
            "run": lambda: (_ for _ in ()).throw(
                TransientSourceError(
                    "provider temporarily unavailable",
                    category="timeout",
                    code="opencli_timeout",
                    stage="browser_eval",
                )
            ),
        }],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )

    assert result["silent"] is False
    assert result["health"] == "degraded"
    source = result["source_results"][0]
    assert source["name"] == "lucifer"
    assert source["status"] == "waiting"
    assert source["resume_policy"] == "validate_repair_then_narrow_resume"
    assert source["repair_required"] is True
    assert source["user_action_required"] is False
    assert source["failure"] == {
        "category": "timeout",
        "code": "opencli_timeout",
        "stage": "browser_eval",
        "retryable": True,
    }
    assert notices == []
    status = service.status()
    assert status["status"] == "degraded"
    assert status["last_sweep"]["health"] == "degraded"
    audit = service.audit()
    assert audit["status"] == "degraded"
    assert audit["safety_status"] == "accepted"
    assert audit["operational_status"] == "degraded"
    assert audit["latest_failures"] == [{
        "source": "lucifer",
        "category": "timeout",
        "code": "opencli_timeout",
        "stage": "browser_eval",
        "retryable": True,
    }]
    assert audit["transient_failure_count"] == 1
    assert "provider temporarily unavailable" not in (
        service.events_path.read_text(encoding="utf-8")
    )

    calls = 0

    def recovered():
        nonlocal calls
        calls += 1
        return {"status": "no_update"}

    progress = WriterProgress.from_dict(
        result["source_results"][0]["writer_progress"]
    )
    _close_validated_repair(
        service,
        progress,
        tmp_path=tmp_path,
        slot="2026-07-27T14:00+08:00",
    )
    service.run([
        {
            "name": "lucifer",
            "run": lambda: {"status": "no_update"},
            "narrow_resume": lambda _surface: recovered(),
        }
    ])
    assert calls == 1
    assert service.status()["status"] == "ready"
    assert service.status()["last_sweep"]["health"] == "healthy"


def test_xiaocao_provider_unavailability_reuses_exact_playback_wait(tmp_path):
    clock = Clock("2026-08-17T07:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    calls = 0
    waiting_item = {
        "identity": "kol-wechat-live",
        "published_at": "2026-08-12T16:48:00+08:00",
        "status": "awaiting_playback",
        "stage": "compressed_capture",
        "capture_job_id": "kol-capture-live",
        "next_poll_not_before": "2026-08-17T08:00:00+08:00",
    }

    def source():
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "status": "waiting",
                "waiting_count": 1,
                "waiting_items": [waiting_item],
            }
        raise TransientSourceError(
            "provider temporarily unavailable",
            category="source_error",
            code="source_temporarily_unavailable",
            stage="source_run",
        )

    first = service.run([{"name": "xiaocao_wechat_live", "run": source}])
    assert first["health"] == "waiting"

    clock.value = datetime.fromisoformat("2026-08-17T08:03:00+08:00")
    second = service.run([{"name": "xiaocao_wechat_live", "run": source}])

    result = second["source_results"][0]
    assert result["status"] == "waiting"
    assert result.get("repair_required") is not True
    assert result["failure"] == {
        "category": "source_error",
        "code": "source_temporarily_unavailable",
        "stage": "source_run",
        "retryable": True,
    }
    assert result["waiting_items"] == [{
        **waiting_item,
        "failure": result["failure"],
        "next_poll_not_before": "2026-08-17T08:20:00+08:00",
    }]
    progress = WriterProgress.from_dict(result["writer_progress"])
    assert progress.status == "wait_until"
    assert progress.item_identity == "kol-wechat-live"
    assert progress.details["deadline"] == "2026-08-17T08:20:00+08:00"
    assert calls == 2


def test_repair_resume_persists_following_wait_for_narrow_recheck(tmp_path):
    clock = Clock("2026-08-31T11:19:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    initial = service.run([{
        "name": "xiaocao_wechat_live",
        "run": lambda: (_ for _ in ()).throw(
            TransientSourceError("temporarily unavailable")
        ),
    }])
    prior = WriterProgress.from_dict(
        initial["source_results"][0]["writer_progress"]
    )
    _close_validated_repair(
        service,
        prior,
        tmp_path=tmp_path,
        slot="2026-08-31T11:00+08:00",
    )
    waiting = {
        "status": "waiting",
        "waiting_count": 1,
        "waiting_items": [{
            "identity": "kol-wechat-latest",
            "status": "awaiting_playback",
            "stage": "compressed_capture",
            "capture_job_id": "kol-capture-latest",
            "next_poll_not_before": "2026-08-31T11:20:00+08:00",
        }],
    }
    following = normalize_source_result(
        "xiaocao_wechat_live",
        waiting,
        failure_revision="a" * 40,
        provider_contract_version="xiaocao_writer_v1",
    )

    service.record_repair_resume(
        "xiaocao_wechat_live",
        prior=prior,
        outcome=waiting,
        following=following,
        slot="2026-08-31T11:00+08:00",
    )

    progress_rows = [
        row for row in service.events()
        if row.get("event") == "source_progressed"
        and row.get("source") == "xiaocao_wechat_live"
    ]
    assert progress_rows[-1]["progress"]["status"] == "wait_until"
    assert progress_rows[-1]["progress"]["item_identity"] == (
        "kol-wechat-latest"
    )
    assert service.status()["last_sweep"]["source_states"][0][
        "waiting_items"
    ][0]["next_poll_not_before"] == "2026-08-31T11:20:00+08:00"


def test_repair_resume_uses_originating_sweep_after_later_partial_sweep(
    tmp_path,
):
    clock = Clock("2026-08-31T11:19:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    initial = service.run([{
        "name": "subscription_video",
        "run": lambda: (_ for _ in ()).throw(
            TransientSourceError("temporarily unavailable")
        ),
    }])
    prior = WriterProgress.from_dict(
        initial["source_results"][0]["writer_progress"]
    )
    _close_validated_repair(
        service,
        prior,
        tmp_path=tmp_path,
        slot="2026-08-31T11:00+08:00",
    )

    clock.value = datetime.fromisoformat("2026-08-31T11:30:00+08:00")
    service.run([{
        "name": "local_partial_source",
        "run": lambda: {"status": "no_update"},
    }])

    waiting = {
        "status": "waiting",
        "waiting_count": 1,
        "waiting_items": [{
            "identity": "subscription_video:source",
            "status": "awaiting_provider",
            "stage": "cloud_transfer_confirmation",
            "next_poll_not_before": "2026-08-31T12:00:00+08:00",
        }],
    }
    following = normalize_source_result(
        "subscription_video",
        waiting,
        failure_revision="a" * 40,
        provider_contract_version="xiaocao_writer_v1",
    )

    service.record_repair_resume(
        "subscription_video",
        prior=prior,
        outcome=waiting,
        following=following,
        slot="2026-08-31T11:00+08:00",
    )

    progress_rows = [
        row for row in service.events()
        if row.get("event") == "source_progressed"
        and row.get("source") == "subscription_video"
    ]
    assert progress_rows[-1]["progress"]["status"] == "wait_until"
    assert service.convergence.pending_resume("subscription_video") is None


def test_source_classifier_preserves_safe_timeout_diagnostic():
    runner = _classified_source(
        "lv_text_image",
        lambda: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "private provider details must not enter the ledger",
                category="timeout",
                code="opencli_timeout",
                stage="browser_eval",
            )
        ),
    )

    with pytest.raises(TransientSourceError) as captured:
        runner()

    assert captured.value.diagnostic() == {
        "category": "timeout",
        "code": "opencli_timeout",
        "stage": "browser_eval",
        "retryable": True,
    }


def test_source_classifier_surfaces_share_authorization_as_user_action():
    runner = _classified_source(
        "lv_text_image",
        lambda: (_ for _ in ()).throw(
            EnrichmentError(
                "subscription share authorization requires user confirmation"
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == "lv_text_image-share-authorization"
    assert "访问确认" in captured.value.action


def test_source_classifier_surfaces_provider_authentication_as_user_action():
    runner = _classified_source(
        "lv_text_image",
        lambda: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "provider authentication is required",
                category="authentication_error",
                code="provider_authentication_required",
                stage="browser_download_authorization",
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == "lv_text_image-provider-authentication"
    assert "重新完成登录或访问授权" in captured.value.action


def test_source_classifier_keeps_wechat_client_login_distinct():
    runner = _classified_source(
        "xiaocao_wechat_live",
        lambda: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "WeChat client login is required",
                category="authentication_error",
                code="wechat_client_login_required",
                stage="wechat_client_authorization",
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == "xiaocao-wechat-client-login"
    assert "不是小鹅通账号" in captured.value.action


def test_source_classifier_surfaces_recorded_course_login_immediately():
    error=EnrichmentDiagnosticError(
        "recorded course account login is required",
        category="authentication_error",
        code="recorded_course_account_login_required",
        stage="recorded_course_authorization",
    )
    error.waiting_items=[dict(
        identity="kol-wechat-original",capture_job_id="kol-original",
        stage="recorded_course_authorization",
    )]
    runner=_classified_source(
        "xiaocao_wechat_live",
        lambda: (_ for _ in ()).throw(error),
    )
    with pytest.raises(UserActionBlocker) as captured:
        runner()
    assert captured.value.blocker_key=="xiaocao-recorded-course-login:kol-wechat-original"
    assert "小鹅通/eLink" in captured.value.action
    assert "无需把账号、密码或验证码提供给 Agent" in captured.value.action
    assert captured.value.waiting_items==error.waiting_items


def test_source_classifier_reports_mac_unlock_without_wechat_login():
    runner = _classified_source(
        "xiaocao_wechat_live",
        lambda: (_ for _ in ()).throw(EnrichmentDiagnosticError(
            "Mac is locked and requires manual unlock",
            category="authentication_error",
            code="mac_locked_manual_unlock_required",
            stage="local_machine_unlock",
        )),
    )
    with pytest.raises(UserActionBlocker) as caught:
        runner()
    assert caught.value.blocker_key == "xiaocao-mac-unlock"
    assert "Mac" in caught.value.action


def test_source_classifier_keeps_mini_program_consent_distinct():
    runner = _classified_source(
        "xiaocao_wechat_live",
        lambda: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "native mini-program consent requires current user confirmation",
                category="authentication_error",
                code="mini_program_consent_required",
                stage="mini_program_consent",
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == "xiaocao-mini-program-consent"
    assert "需在手机上完成登录" not in captured.value.action


def test_source_classifier_surfaces_provider_captcha_as_user_action():
    runner = _classified_source(
        "lv_text_image",
        lambda: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "provider captcha is required",
                category="authentication_error",
                code="provider_captcha_required",
                stage="browser_download_authorization",
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == "lv_text_image-provider-captcha"
    assert "验证码和访问授权" in captured.value.action


def test_narrow_source_provider_failure_becomes_bounded_wait(monkeypatch):
    monkeypatch.setattr(
        kol_daily_script,
        "_next_source_poll_not_before",
        lambda: "2026-08-19T17:00:00+08:00",
    )
    runner = _classified_narrow_source(
        "lv_text_image",
        lambda _surface: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "household context provider is temporarily unavailable",
                category="provider_error",
                code="lianghui_mcp_request_failed",
                stage="household_context",
            )
        ),
    )

    result = runner("lv_text_image:source")
    progress = WriterProgress.from_dict(result["writer_progress"])

    assert progress.status == "wait_until"
    assert progress.item_identity == "source"
    assert progress.details["narrow_resume_surface"] == (
        "lv_text_image:source"
    )
    assert progress.details["deadline"] == "2026-08-19T17:00:00+08:00"
    assert result["waiting_items"][0]["next_poll_not_before"] == (
        "2026-08-19T17:00:00+08:00"
    )


def test_narrow_source_failure_preserves_exact_item_identity(monkeypatch):
    monkeypatch.setattr(
        kol_daily_script,
        "_next_source_poll_not_before",
        lambda: "2026-08-19T17:00:00+08:00",
    )
    runner = _classified_narrow_source(
        "lv_text_image",
        lambda _surface: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "provider temporarily unavailable",
                category="provider_error",
                code="source_temporarily_unavailable",
                stage="source_run",
            )
        ),
    )

    result = runner("lv_text_image:item-1")
    progress = WriterProgress.from_dict(result["writer_progress"])

    assert progress.item_identity == "item-1"
    assert progress.details["narrow_resume_surface"] == (
        "lv_text_image:item-1"
    )


def test_narrow_xiaocao_source_unavailability_becomes_bounded_wait(monkeypatch):
    monkeypatch.setattr(
        kol_daily_script,
        "_next_source_poll_not_before",
        lambda: "2026-08-19T18:00:00+08:00",
    )
    runner = _classified_narrow_source(
        "xiaocao_wechat_live",
        lambda _surface: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "bound provider is temporarily unavailable",
                category="source_error",
                code="source_temporarily_unavailable",
                stage="source_run",
            )
        ),
    )

    result = runner("xiaocao_wechat_live:source")

    assert result["waiting_items"][0]["next_poll_not_before"] == (
        "2026-08-19T18:00:00+08:00"
    )

    assert kol_daily_script.BOUNDED_SOURCE_FAILURES == frozenset({
        ("source_error", "source_temporarily_unavailable"),
    })


def test_source_classifier_isolates_unavailable_semantic_input():
    runner = _classified_source(
        "subscription_video",
        lambda: (_ for _ in ()).throw(
            SemanticInputUnavailable("private input detail")
        ),
    )

    with pytest.raises(TransientSourceError) as captured:
        runner()

    assert captured.value.diagnostic() == {
        "category": "input_error",
        "code": "semantic_input_unavailable",
        "stage": "semantic_input",
        "retryable": True,
    }
    assert "private input detail" not in str(captured.value)


def test_one_lv_full_snapshot_is_reused_by_both_adapters(monkeypatch, tmp_path):
    listing = {
        "status": "ok",
        "complete_scan": True,
        "entries": [{
            "provider_file_id": "lv-one",
            "path": "/share/one.mp4",
            "name": "one.mp4",
            "is_dir": False,
            "size": 123,
            "modified_at": 1_785_000_000,
        }],
    }
    calls = {"full_scan": 0, "video_scan": 0}

    class FakeLv:
        @classmethod
        def from_config(cls, *_args, **_kwargs):
            return cls()

        def _read_opencli_listing(self, **_kwargs):
            calls["full_scan"] += 1
            return listing

        def poll_opencli(self, *, listing: dict, **_kwargs):
            assert listing is not None
            assert listing is globals_listing

        @staticmethod
        def pending_items():
            return []

    class FakeVideos:
        def __init__(self, *_args, **_kwargs):
            pass

        def scan_opencli(self, *, lv_listing: dict, **_kwargs):
            calls["video_scan"] += 1
            assert lv_listing is globals_listing

        @staticmethod
        def pending_items():
            return []

    globals_listing = listing
    monkeypatch.setattr(kol_daily_script, "LvSubscriptionService", FakeLv)
    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService", FakeVideos)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        lv_output_dir=tmp_path / "lv",
        video_output_dir=tmp_path / "videos",
        config=tmp_path / "config.yaml",
        lv_session="lv-session",
        private_session="private-session",
        enrichment_session="enrichment-session",
        opencli_profile="profile",
    )
    runtime._lv_service = None
    runtime._lv_listing = None
    runtime._lv_listing_error = None

    assert runtime.lv() == {"status": "no_update"}
    assert runtime.videos() == {"status": "no_update"}
    assert calls == {"full_scan": 1, "video_scan": 1}


def test_lv_pending_failure_isolated_without_blocking_later_pdf(
    monkeypatch,
    tmp_path,
):
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text("{}", encoding="utf-8")
    calls = []
    failures = []

    class FakeLv:
        def poll_opencli(self, **_kwargs):
            return None

        @staticmethod
        def pending_items():
            return [
                {
                    "identity": "historical-bad",
                    "version_key": "historical-version",
                    "name": "历史坏状态.pdf",
                    "path": "/报告/历史坏状态.pdf",
                    "media_type": "pdf",
                    "size": 10,
                    "modified_at": 200,
                    "stage": "downloaded",
                },
                {
                    "identity": "new-good",
                    "version_key": "new-version",
                    "name": "大摩拆解.pdf",
                    "path": "/报告/大摩拆解.pdf",
                    "media_type": "pdf",
                    "size": 20,
                    "modified_at": 100,
                    "stage": "discovered",
                },
            ]

        @staticmethod
        def metadata_companion_proof(*_args, **_kwargs):
            return None

        def download_opencli(self, identity, **_kwargs):
            calls.append(identity)
            if identity == "historical-bad":
                raise EnrichmentError(
                    "subscription browser download receipt is not evidence-bound"
                )
            return {"status": "completed"}

        @staticmethod
        def ingest_browser_download(identity):
            return {
                "identity": identity,
                "version_key": "new-version",
                "media_type": "pdf",
                "evidence_path": "/immutable/new.pdf",
                "evidence_sha256": "f" * 64,
            }

        @staticmethod
        def prepare_analysis_request(_ingest):
            return {"request_path": "/runtime/request.json"}

        @staticmethod
        def record_pdf_relationship(_identity, *, bundle_path, **_kwargs):
            assert bundle_path == globals_bundle_path
            return {
                "status": "completed",
                "route": "companion_suppressed",
                "identity": "new-good",
                "version_key": "new-version",
                "business_effects": {
                    "report": "not_created",
                    "notification": "not_created",
                    "book_kol_us": "not_created",
                    "durable_knowledge": "not_created",
                },
            }

        @staticmethod
        def record_item_failure(identity, *, failure, retryable):
            failures.append((identity, failure, retryable))

    globals_bundle_path = bundle_path
    monkeypatch.setattr(
        kol_daily_script,
        "_read_agent_path",
        lambda *_args, **_kwargs: bundle_path,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_require_canonical_semantic_artifact",
        lambda path, _request: path,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        lv_output_dir=tmp_path / "lv",
        video_output_dir=tmp_path / "videos",
        lv_session="lv-session",
        opencli_profile=None,
        decision_output_dir=tmp_path / "decisions",
    )
    runtime._lv_service = FakeLv()
    runtime._lv_listing = {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }
    runtime._lv_listing_error = None

    result = runtime.lv()

    assert calls == ["historical-bad", "new-good"]
    assert result["status"] == "completed"
    assert result["suppressed_companion_count"] == 1
    assert result["waiting_count"] == 1
    assert result["events"][0]["event_id"] == "new-good"
    assert result["events"][0]["knowledge_effect"]["status"] == (
        "no_reusable_knowledge"
    )
    assert failures == [(
        "historical-bad",
        {
            "category": "state_error",
            "code": "download_receipt_not_evidence_bound",
            "stage": "download_reconciliation",
        },
        False,
    )]


def test_lv_claimed_pdf_companion_is_not_suppressed_retroactively(tmp_path):
    calls = []
    failures = []

    class FakeLv:
        @staticmethod
        def poll_opencli(**_kwargs):
            return None

        @staticmethod
        def pending_items():
            return [{
                "identity": "claimed-pdf",
                "version_key": "claimed-version",
                "name": "8月17日会员直播gpt总结.pdf",
                "path": "/直播回放/2026年8月/8月17日会员直播gpt总结.pdf",
                "media_type": "pdf",
                "size": 100,
                "modified_at": 200,
                "stage": "download_claimed",
            }]

        @staticmethod
        def metadata_companion_proof(*_args, **_kwargs):
            return {"document_role": "video_summary"}

        @staticmethod
        def record_metadata_companion_suppression(*_args, **_kwargs):
            raise AssertionError(
                "an acquired PDF must not be retroactively suppressed"
            )

        @staticmethod
        def download_opencli(identity, **_kwargs):
            calls.append(identity)
            raise EnrichmentError(
                "subscription browser download receipt is not evidence-bound"
            )

        @staticmethod
        def record_item_failure(identity, *, failure, retryable):
            failures.append((identity, failure, retryable))
            return {"claim_status": "claimed"}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        lv_session="lv-session",
        opencli_profile=None,
    )
    runtime._lv_service = FakeLv()
    runtime._lv_listing = {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }
    runtime._lv_listing_error = None
    runtime._complete_lv_video_transcripts = lambda: []

    assert not runtime._metadata_companion_suppression_is_safe({
        "media_type": "pdf",
        "stage": "download_claimed",
    })

    result = runtime.lv()

    assert calls == ["claimed-pdf"]
    assert result["status"] == "waiting"
    assert failures == [(
        "claimed-pdf",
        {
            "category": "state_error",
            "code": "download_receipt_not_evidence_bound",
            "stage": "download_reconciliation",
        },
        False,
    )]


def test_lv_native_save_prompt_stays_internal_and_does_not_request_user(tmp_path):
    failures = []

    class FakeLv:
        def poll_opencli(self, **_kwargs):
            return None

        @staticmethod
        def pending_items():
            return [{
                "identity": "e" * 64,
                "version_key": "v" * 64,
                "name": "大摩拆解.pdf",
                "path": "/报告/大摩拆解.pdf",
                "media_type": "pdf",
                "size": 768188,
                "modified_at": 1785774466,
                "stage": "download_claimed",
            }]

        @staticmethod
        def metadata_companion_proof(*_args, **_kwargs):
            return None

        @staticmethod
        def download_opencli(*_args, **_kwargs):
            raise EnrichmentDiagnosticError(
                "native save prompt",
                category="local_recovery",
                code="download_prompt_internal_recovery",
                stage="browser_download_prompt",
            )

        @staticmethod
        def record_item_failure(identity, *, failure, retryable):
            failures.append((identity, failure, retryable))

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        lv_session="lv-session",
        opencli_profile=None,
    )
    runtime._lv_service = FakeLv()
    runtime._lv_listing = {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }
    runtime._lv_listing_error = None
    runtime._complete_lv_video_transcripts = lambda: []

    result = runtime.lv()

    assert result["status"] == "waiting"
    assert failures == [(
        "e" * 64,
        {
            "category": "local_recovery",
            "code": "download_prompt_internal_recovery",
            "stage": "browser_download_prompt",
        },
        True,
    )]


def test_video_history_failure_isolated_after_latest_lv_priority(
    monkeypatch,
    tmp_path,
):
    calls = []
    failures = []
    latest_lv = {
        "identity": "latest-lv",
        "version_key": "latest-version",
        "name": "8月3日 (1).mp4",
        "path": "/share/8月3日 (1).mp4",
        "source": "baidu_subscription_share_browser",
        "modified_at": 200,
        "version_first_seen_at": "2026-08-04T07:00:00+08:00",
    }
    historical = {
        "identity": "historical-lucifer",
        "version_key": "historical-version",
        "name": "第一段.mp4",
        "path": "/private/第一段.mp4",
        "source": "baidu_private_folder",
        "modified_at": 100,
        "version_first_seen_at": "2026-07-28T12:00:00+08:00",
    }

    class FakeVideos:
        def __init__(self, *_args, **_kwargs):
            pass

        def scan_opencli(self, **_kwargs):
            return None

        @staticmethod
        def pending_items():
            return [historical, latest_lv]

        @staticmethod
        def advance_item(item, **_kwargs):
            calls.append(item["identity"])
            if item["identity"] == "historical-lucifer":
                raise EnrichmentError("OpenCLI browser command timed out")
            return {
                "status": "waiting_cloud_transfer_receipt",
                "stage": "source_acquisition",
                "next_poll_not_before": "2026-08-04T13:10:00+08:00",
            }

        @staticmethod
        def record_item_failure(item, *, failure, retryable):
            failures.append((item["identity"], failure, retryable))

    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService", FakeVideos)
    monkeypatch.setattr(
        kol_daily_script,
        "_require_canonical_semantic_artifact",
        lambda path, _request: path,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        video_output_dir=tmp_path / "videos",
        config=tmp_path / "config.yaml",
        lv_session="lv-session",
        private_session="private-session",
        enrichment_session="enrichment-session",
        opencli_profile=None,
    )
    runtime._lv_listing = {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }
    runtime._lv_listing_error = None

    result = runtime.videos()

    assert calls == ["latest-lv", "historical-lucifer"]
    assert result["status"] == "waiting"
    assert result["waiting_count"] == 2
    assert failures == [(
        "historical-lucifer",
        {
            "category": "timeout",
            "code": "opencli_timeout",
            "stage": "browser_command",
        },
        True,
    )]


def test_video_transfer_blocker_projects_all_blocked_lv_claims(
    monkeypatch,
    tmp_path,
):
    video_output = tmp_path / "videos"
    items = [
        {
            "identity": "latest-video",
            "version_key": "latest-version",
            "name": "8月27日.mp4",
            "source": "baidu_subscription_share_browser",
            "media_type": "video",
            "remote_activity_at": 200,
        },
        {
            "identity": "older-video",
            "version_key": "older-version",
            "name": "8月24日.mp4",
            "source": "baidu_subscription_share_browser",
            "media_type": "video",
            "remote_activity_at": 100,
        },
    ]
    for item in items:
        claim_path = (
            video_output
            / "claims"
            / f"lv_transfer_{item['version_key']}.json"
        )
        claim_path.parent.mkdir(parents=True, exist_ok=True)
        claim_path.write_text(
            json.dumps({
                "claim_id": f"claim-{item['version_key']}",
                "status": "blocked",
                "blocker_key": "lv-cloud-transfer-not-materialized",
                "reconciliation_status": (
                    "exact_private_copy_absent_after_bounded_retry"
                ),
                "provider_outcome": "unobserved",
                "side_effect_uncertain": False,
                "trigger_attempt": 2,
                "source_identity": item["identity"],
                "source_version_key": item["version_key"],
            }),
            encoding="utf-8",
        )

    class FakeVideos:
        def __init__(self, *_args, **_kwargs):
            pass

        @staticmethod
        def scan_opencli(**_kwargs):
            return None

        @staticmethod
        def pending_items():
            return items

        @staticmethod
        def advance_item(_item, **_kwargs):
            raise EnrichmentError(
                "Lv cloud transfer did not materialize after bounded "
                "exact reconciliation"
            )

    monkeypatch.setattr(
        kol_daily_script,
        "SubscriptionVideoService",
        FakeVideos,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        video_output_dir=video_output,
        config=tmp_path / "config.yaml",
        lv_session="lv-session",
        private_session="private-session",
        enrichment_session="enrichment-session",
        opencli_profile=None,
    )
    runtime._lv_listing_for_sweep = lambda: {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }

    with pytest.raises(UserActionBlocker) as captured:
        runtime.videos()

    blocker = captured.value
    assert blocker.claim_receipt_summary == {
        "claim_count": 2,
        "receipt_count": 0,
        "uncertain_effect_count": 2,
    }
    assert blocker.waiting_items[0]["identity"] == (
        "subscription_video:source"
    )
    assert [
        row["name"] for row in blocker.waiting_items[0]["blocked_items"]
    ] == ["8月27日.mp4", "8月24日.mp4"]


def test_video_deterministic_failure_stops_same_root_fanout_with_repair_progress(
    monkeypatch,
    tmp_path,
):
    calls = []
    failures = []
    pending = [
        {
            "identity": "image-1",
            "version_key": "version-1",
            "name": "图片1.png",
            "path": "/课程/路西法全套/图片1.png",
            "source": "baidu_private_folder",
            "media_type": "image",
            "remote_activity_at": 200,
        },
        {
            "identity": "image-2",
            "version_key": "version-2",
            "name": "图片2.png",
            "path": "/课程/路西法全套/图片2.png",
            "source": "baidu_private_folder",
            "media_type": "image",
            "remote_activity_at": 100,
        },
    ]

    class FakeVideos:
        def __init__(self, *_args, **_kwargs):
            pass

        def scan_opencli(self, **_kwargs):
            return None

        @staticmethod
        def pending_items():
            return pending

        @staticmethod
        def advance_item(item, **_kwargs):
            calls.append(item["identity"])
            raise EnrichmentDiagnosticError(
                "private protocol detail",
                category="protocol_error",
                code="opencli_invalid_json",
                stage="browser_command",
            )

        @staticmethod
        def record_item_failure(item, *, failure, retryable):
            failures.append((item["identity"], failure, retryable))
            return {"claim_status": "claimed"}

    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService", FakeVideos)
    monkeypatch.setattr(kol_daily_script, "_writer_failure_revision", lambda: "a" * 40)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        video_output_dir=tmp_path / "videos",
        config=tmp_path / "config.yaml",
        lv_session="lv-session",
        private_session="private-session",
        enrichment_session="enrichment-session",
        opencli_profile=None,
    )
    runtime._lv_listing = {"status": "ok", "complete_scan": True, "entries": []}
    runtime._lv_listing_error = None

    result = runtime.videos()

    assert calls == ["image-1"]
    assert failures == [(
        "image-1",
        {
            "category": "protocol_error",
            "code": "opencli_invalid_json",
            "stage": "browser_command",
        },
        True,
    )]
    assert result["repair_required"] is True
    progress = WriterProgress.from_dict(result["writer_progress"])
    assert progress.failure["code"] == "opencli_invalid_json"
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }
    assert progress.details["affected_set_digest"] == affected_set_digest([
        {"identity": row["identity"], "version_key": row["version_key"]}
        for row in pending
    ])


def test_video_semantic_eof_waits_and_next_run_reuses_persisted_request(
    monkeypatch,
    tmp_path,
):
    video_output = tmp_path / "videos"
    evidence = tmp_path / "transcript.txt"
    evidence.write_text("完整逐字稿证据", encoding="utf-8")
    evidence_sha256 = hashlib.sha256(evidence.read_bytes()).hexdigest()
    version_key = "v" * 64
    identity = "i" * 64
    request_path = video_output / "artifacts" / version_key / "analysis_request.json"
    item = {
        "identity": identity,
        "version_key": version_key,
        "name": "8月3日 (1).mp4",
        "path": "/直播回放/2026年8月/8月3日 (1).mp4",
        "source": "baidu_subscription_share_browser",
        "author": "吕晓彤",
        "media_type": "video",
        "size": 5_508_885_608,
        "modified_at": 1_785_772_456,
        "version_first_seen_at": "2026-08-04T07:00:00+08:00",
    }
    historical_item = {
        **item,
        "identity": "h" * 64,
        "version_key": "w" * 64,
        "name": "historical.mp4",
        "path": "/historical.mp4",
        "source": "baidu_private_folder",
        "author": "路西法",
        "modified_at": 1_748_323_280,
    }
    advance_calls = []
    decision_calls = []
    pending_calls = 0

    def analysis_request():
        request_path.parent.mkdir(parents=True, exist_ok=True)
        request = {
            "event": "subscription_video_analysis_input_required",
            "source": item["source"],
            "author": item["author"],
            "title": item["name"],
            "publication_time": "2026-08-03T00:00:00+08:00",
            "source_identity": identity,
            "source_version_key": version_key,
            "evidence_path": str(evidence.resolve()),
            "evidence_sha256": evidence_sha256,
            "transcript_path": str(evidence.resolve()),
            "transcript_sha256": evidence_sha256,
            "analysis_request_path": str(request_path.resolve()),
        }
        request_path.write_text(json.dumps(request), encoding="utf-8")
        return request

    class FakeVideos:
        def __init__(self, *_args, **_kwargs):
            pass

        @staticmethod
        def scan_opencli(**_kwargs):
            return None

        @staticmethod
        def pending_items():
            nonlocal pending_calls
            pending_calls += 1
            if pending_calls == 1:
                return [item, historical_item]
            return [item]

        @staticmethod
        def advance_item(requested, **_kwargs):
            advance_calls.append(requested["identity"])
            return analysis_request()

        @staticmethod
        def decide_item(requested, *, bundle_path, **_kwargs):
            decision_calls.append((requested["identity"], Path(bundle_path)))
            result_path = tmp_path / "decision-result.json"
            result_path.write_text(json.dumps({
                "items": [{
                    "daily_terminal": {
                        "kind": "source_event",
                        "event_id": identity,
                    },
                }],
            }), encoding="utf-8")
            return {"decision_result_path": str(result_path)}

    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService", FakeVideos)
    monkeypatch.setattr(
        kol_daily_script,
        "_require_canonical_semantic_artifact",
        lambda path, _request: path,
    )
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        video_output_dir=video_output,
        config=tmp_path / "config.yaml",
        decision_output_dir=tmp_path / "decisions",
        lv_session="lv-session",
        private_session="private-session",
        enrichment_session="enrichment-session",
        opencli_profile=None,
    )
    runtime._lv_listing = {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }
    runtime._lv_listing_error = None
    runtime._pipeline = lambda _context: object()

    monkeypatch.setattr(kol_daily_script.sys, "stdin", io.StringIO(""))
    first = runtime.videos()

    assert first["status"] == "waiting"
    assert first["waiting_count"] == 1
    assert first["waiting_items"] == [{
        "identity": identity,
        "version_key": version_key,
        "name": item["name"],
        "author": item["author"],
        "status": "waiting_semantic_input",
        "stage": "waiting_semantic_input",
        "analysis_request_path": str(request_path.resolve()),
        "evidence_path": str(evidence.resolve()),
        "evidence_sha256": evidence_sha256,
        "semantic_request_preserved": True,
        "external_business_effects_replayed": False,
    }]
    assert advance_calls == [identity]
    assert decision_calls == []

    bundle = tmp_path / "bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        kol_daily_script.sys,
        "stdin",
        io.StringIO(json.dumps({"bundle_path": str(bundle)}) + "\n"),
    )
    second = runtime.videos()

    assert second["status"] == "completed"
    assert advance_calls == [identity]
    assert decision_calls == [(identity, bundle.resolve())]


def test_video_structured_resume_reuses_persisted_bundle_and_records_receipt(
    monkeypatch,
    tmp_path,
):
    video_output = tmp_path / "videos"
    version_key = "v" * 64
    identity = "i" * 64
    evidence = tmp_path / "transcript.txt"
    evidence.write_text("完整逐字稿证据", encoding="utf-8")
    evidence_sha256 = hashlib.sha256(evidence.read_bytes()).hexdigest()
    artifact_dir = video_output / "artifacts" / version_key
    artifact_dir.mkdir(parents=True)
    bundle_path = artifact_dir / "validated_bundle.json"
    bundle_path.write_text("canonical bundle", encoding="utf-8")
    request_path = artifact_dir / "analysis_request.json"
    request_path.write_text(
        json.dumps({
            "event": "subscription_video_analysis_input_required",
            "source": "baidu_subscription_share_browser",
            "author": "吕晓彤",
            "title": "8月3日.mp4",
            "publication_time": "2026-08-03T00:00:00+08:00",
            "source_identity": identity,
            "source_version_key": version_key,
            "evidence_path": str(evidence.resolve()),
            "evidence_sha256": evidence_sha256,
            "artifact_dir": str(artifact_dir.resolve()),
        }),
        encoding="utf-8",
    )
    item = {
        "identity": identity,
        "version_key": version_key,
        "name": "8月3日.mp4",
        "path": "/直播回放/2026年8月/8月3日.mp4",
        "source": "baidu_subscription_share_browser",
        "author": "吕晓彤",
        "media_type": "video",
        "size": 5,
        "modified_at": 1_785_772_456,
    }
    decisions = []

    class FakeVideos:
        def __init__(self, *_args, **_kwargs):
            pass

        @staticmethod
        def pending_items():
            return [item]

        @staticmethod
        def decide_item(requested, *, bundle_path, **_kwargs):
            decisions.append((requested["identity"], Path(bundle_path)))
            result_path = tmp_path / "decision-result.json"
            result_path.write_text(
                json.dumps({
                    "items": [{
                        "daily_terminal": {
                            "kind": "source_event",
                            "event_id": identity,
                        },
                    }],
                }),
                encoding="utf-8",
            )
            return {"decision_result_path": str(result_path)}

    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService", FakeVideos)
    monkeypatch.setattr(
        kol_daily_script,
        "_require_canonical_semantic_artifact",
        lambda path, _request: path,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "_video_publication_context",
        lambda _item, _state: object(),
    )
    monkeypatch.setattr(kol_daily_script.sys, "stdin", io.StringIO(""))
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        video_output_dir=video_output,
        config=tmp_path / "config.yaml",
        decision_output_dir=tmp_path / "decisions",
        lv_session="lv-session",
        private_session="private-session",
        enrichment_session="enrichment-session",
        opencli_profile=None,
    )
    runtime._pipeline = lambda _context: object()
    progress = WriterProgress.structured_input(
        item_identity=identity,
        stage="waiting_semantic_input",
        request_kind="subscription_video_analysis_input_required",
        request_id="request-1",
        request_schema_version=1,
        immutable_bindings={
            "identity": identity,
            "version_key": version_key,
            "evidence_sha256": evidence_sha256,
        },
        response_field="bundle_path",
        claim_receipt_summary={
            "claim_count": 0,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
    )

    result = runtime.videos_structured_input(progress)

    assert result["outcome"]["status"] == "completed"
    assert result["structured_input_receipt"]["event"] == (
        "structured_input_consumed"
    )
    assert result["structured_input_receipt"]["response_sha256"] == hashlib.sha256(
        bundle_path.read_bytes()
    ).hexdigest()
    assert decisions == [(identity, bundle_path.resolve())]


def test_hourly_semantic_consumer_rejects_bundle_without_receipt(tmp_path):
    bundle = tmp_path / "legacy-bundle.json"
    bundle.write_text('{"schema_version":1,"items":[]}', encoding="utf-8")

    with pytest.raises(SemanticBundleError, match="receipt"):
        kol_daily_script._require_canonical_semantic_artifact(
            bundle,
            {
                "source_identity": "i" * 64,
                "source_version_key": "v" * 64,
                "evidence_sha256": "e" * 64,
            },
        )


def test_pdf_companion_publication_context_merges_explicit_source_parts(tmp_path):
    original = tmp_path / "report.pdf"
    original.write_bytes(b"%PDF-evidence")
    ingest = {
        "identity": "pdf-identity",
        "version_key": "pdf-version",
        "original_path": str(original),
        "evidence_sha256": "a" * 64,
        "media_type": "pdf",
        "published_at": "2026-08-04T03:22:06+08:00",
    }
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(json.dumps({
        "items": [{
            "episode_relationship": {
                "document_role": "video_summary",
                "primary_source_status": "complete",
                "semantic_comparison": {
                    "substantive_new_points": True,
                },
                "related_source_part": {
                    "identity": "video-identity",
                    "version_key": "video-version",
                    "size": 5_508_885_608,
                    "media_type": "video",
                    "transcript_sha256": "b" * 64,
                },
            },
        }],
    }))

    context = _lv_publication_context(ingest, bundle_path)

    assert context.source_identity not in {"pdf-identity", "video-identity"}
    assert context.media_types == ("pdf", "video")
    assert [row["identity"] for row in context.source_parts] == [
        "pdf-identity",
        "video-identity",
    ]
    assert [row["evidence_sha256"] for row in context.source_parts] == [
        "a" * 64,
        "b" * 64,
    ]


def test_consecutive_same_failure_requests_internal_repair_without_notifying(tmp_path):
    clock = Clock("2026-07-27T14:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    notices = []
    attempts = 0

    def failing():
        nonlocal attempts
        attempts += 1
        raise TransientSourceError(
            "private details must not be persisted",
            category="timeout",
            code="share_list_timeout",
            stage="listing_validation",
        )

    first = service.run(
        [{"name": "lv_text_image", "run": failing}],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )
    clock.value = datetime.fromisoformat("2026-07-27T15:00:00+08:00")
    second = service.run(
        [{"name": "lv_text_image", "run": failing}],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )
    clock.value = datetime.fromisoformat("2026-07-27T16:00:00+08:00")
    third = service.run(
        [{"name": "lv_text_image", "run": failing}],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )

    assert first["health"] == "degraded"
    assert second["health"] == "degraded"
    assert third["health"] == "degraded"
    assert attempts == 1
    assert notices == []
    assert second["source_results"][0]["repair_required"] is True
    assert second["source_results"][0]["user_action_required"] is False
    assert third["source_results"][0]["repair_required"] is True
    audit = service.audit()
    assert audit["operational_status"] == "degraded"
    assert audit["operational_reminder_count"] == 0
    assert audit["repair_required_count"] == 3
    assert audit["latest_repairs"][0]["source"] == "lv_text_image"
    events = service.events()
    exhausted = [
        row for row in events if row["event"] == "source_recovery_exhausted"
    ]
    assert exhausted == []


@pytest.mark.parametrize(
    "category",
    [
        "code_error",
        "schema_error",
        "environment_error",
        "provider_contract_error",
        "control_plane_handler_error",
    ],
)
def test_deterministic_internal_failure_is_agent_owned_on_first_result(
    tmp_path,
    category,
):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-08-08T07:30:00+08:00"),
    )

    def failing():
        raise TransientSourceError(
            "private diagnostic text",
            category=category,
            code="deterministic_fixture_failure",
            stage="source_run",
        )

    result = service.run([{"name": "lv_text_image", "run": failing}])

    source = result["source_results"][0]
    assert source["repair_required"] is True
    progress = WriterProgress.from_dict(source["writer_progress"])
    assert progress.status == "repair_required"
    assert progress.ownership == "agent"
    assert progress.retryability == "retryable"


def test_lv_download_frame_fault_returns_repair_progress_and_stops_fanout(
    tmp_path,
    monkeypatch,
):
    calls: list[str] = []
    failure_revision = "a" * 40

    class FakeService:
        @staticmethod
        def poll_opencli(**_kwargs):
            return {"status": "ok"}

        @staticmethod
        def pending_items():
            return [
                {
                    "identity": "identity-1",
                    "version_key": "version-1",
                    "name": "fixture-1.png",
                    "media_type": "image",
                    "modified_at": 2,
                    "path": "/fixture-1.png",
                },
                {
                    "identity": "identity-2",
                    "version_key": "version-2",
                    "name": "fixture-2.png",
                    "media_type": "image",
                    "modified_at": 1,
                    "path": "/fixture-2.png",
                },
            ]

        @staticmethod
        def metadata_companion_proof(*_args, **_kwargs):
            return None

        @staticmethod
        def download_opencli(identity, **_kwargs):
            calls.append(identity)
            raise EnrichmentDiagnosticError(
                "private provider error text",
                category="identity_error",
                code="blocked_download_frame_missing",
                stage="browser_download_recovery",
            )

        @staticmethod
        def record_item_failure(identity, *, failure, retryable):
            assert identity == "identity-1"
            assert failure == {
                "category": "identity_error",
                "code": "blocked_download_frame_missing",
                "stage": "browser_download_recovery",
            }
            assert retryable is True
            return {"claim_status": "claimed"}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        lv_session="lv-session",
        opencli_profile=None,
    )
    runtime._lv_service_for_sweep = lambda: FakeService()
    runtime._lv_listing_for_sweep = lambda: {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }
    runtime._complete_lv_video_transcripts = lambda: []
    monkeypatch.setattr(
        kol_daily_script,
        "_writer_failure_revision",
        lambda: failure_revision,
    )

    result = runtime.lv()

    assert calls == ["identity-1"]
    assert result["status"] == "waiting"
    assert result["repair_required"] is True
    assert result["resume_policy"] == "validate_repair_then_narrow_resume"
    assert result["user_action_required"] is False
    progress = WriterProgress.from_dict(result["writer_progress"])
    assert progress.status == "repair_required"
    assert progress.ownership == "agent"
    assert progress.retryability == "retryable"
    fingerprint = FailureFingerprint.from_dict(progress.failure)
    assert fingerprint.failure_revision == failure_revision
    assert fingerprint.code == "blocked_download_frame_missing"
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }


def test_lv_provider_filtered_fault_preserves_claim_and_stops_retry(
    tmp_path,
    monkeypatch,
):
    class FakeService:
        @staticmethod
        def poll_opencli(**_kwargs):
            return {"status": "ok"}

        @staticmethod
        def pending_items():
            return [{
                "identity": "identity-filtered",
                "version_key": "version-filtered",
                "name": "fixture-filtered.png",
                "media_type": "image",
                "modified_at": 2,
                "path": "/fixture-filtered.png",
            }]

        @staticmethod
        def metadata_companion_proof(*_args, **_kwargs):
            return None

        @staticmethod
        def download_opencli(*_args, **_kwargs):
            raise EnrichmentDiagnosticError(
                "provider filtered the exact file",
                category="provider_error",
                code="provider_download_filtered",
                stage="provider_download_link",
            )

        @staticmethod
        def record_item_failure(identity, *, failure, retryable):
            assert identity == "identity-filtered"
            assert failure == {
                "category": "provider_error",
                "code": "provider_download_filtered",
                "stage": "provider_download_link",
            }
            assert retryable is False
            return {"claim_status": "claimed"}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        lv_session="lv-session",
        opencli_profile=None,
    )
    runtime._lv_service_for_sweep = lambda: FakeService()
    runtime._lv_listing_for_sweep = lambda: {
        "status": "ok",
        "complete_scan": True,
        "entries": [],
    }
    runtime._complete_lv_video_transcripts = lambda: []
    monkeypatch.setattr(
        kol_daily_script,
        "_writer_failure_revision",
        lambda: "b" * 40,
    )

    result = runtime.lv()

    assert result["repair_required"] is True
    progress = WriterProgress.from_dict(result["writer_progress"])
    assert progress.failure["code"] == "provider_download_filtered"
    assert progress.retryability == "not_retryable"
    assert progress.details["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }


def test_lv_generic_browser_failure_preserves_pending_claim_summary():
    class FakeService:
        @staticmethod
        def pending_items():
            return [{
                "identity": "identity-browser-failure",
                "version_key": "version-browser-failure",
                "name": "fixture-browser-failure.png",
                "media_type": "image",
                "modified_at": 2,
                "path": "/fixture-browser-failure.png",
            }]

        @staticmethod
        def metadata_companion_proof(*_args, **_kwargs):
            return None

        @staticmethod
        def download_opencli(*_args, **_kwargs):
            raise EnrichmentDiagnosticError(
                "provider browser command failed",
                category="transport_error",
                code="opencli_command_failed",
                stage="browser_download_recovery",
            )

        @staticmethod
        def record_item_failure(*_args, **_kwargs):
            return {"claim_status": "claimed"}

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(
        lv_session="lv-session",
        opencli_profile=None,
    )
    runtime._lv_service_for_sweep = lambda: FakeService()
    runtime._complete_lv_video_transcripts = lambda: []

    result = runtime.lv(refresh_listing=False)

    assert result["status"] == "waiting"
    assert result["claim_receipt_summary"] == {
        "claim_count": 1,
        "receipt_count": 0,
        "uncertain_effect_count": 0,
    }


def test_open_writer_repair_remains_authoritative_until_matching_closure(tmp_path):
    clock = Clock("2026-08-08T07:30:00+08:00")
    coordinator = DailyCoordinator(tmp_path / "daily", now=clock)
    calls = 0
    fingerprint = FailureFingerprint(
        adapter="lv_text_image",
        category="identity_error",
        code="blocked_download_frame_missing",
        stage="browser_download_recovery",
        failure_revision="a" * 40,
        provider_contract_version="baidu_netdisk_download_v1",
    )
    progress = WriterProgress.repair_required(
        item_identity="identity-1",
        fingerprint=fingerprint,
        repair_revision=None,
        affected_set_digest="d" * 64,
        claim_receipt_summary={
            "claim_count": 1,
            "receipt_count": 0,
            "uncertain_effect_count": 0,
        },
        targeted_test_profile="kol_lv_download_recovery",
        narrow_resume_surface="lv_text_image:identity-1",
        retryability="retryable",
    )

    def first_failure():
        nonlocal calls
        calls += 1
        return {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [{
                "identity": "identity-1",
                "version_key": "version-1",
                "stage": "browser_download_recovery",
            }],
            "repair_required": True,
            "retryable": False,
            "user_action_required": False,
            "writer_progress": progress.to_dict(),
        }

    coordinator.run([{"name": "lv_text_image", "run": first_failure}])
    clock.value = datetime.fromisoformat("2026-08-08T08:30:00+08:00")

    def generic_wait_that_must_not_run():
        raise AssertionError("open repair must retain current task ownership")

    second = coordinator.run(
        [{"name": "lv_text_image", "run": generic_wait_that_must_not_run}]
    )

    assert calls == 1
    assert second["health"] == "degraded"
    assert second["source_results"][0]["repair_required"] is True
    assert WriterProgress.from_dict(
        second["source_results"][0]["writer_progress"]
    ) == progress
    audit = coordinator.audit()
    assert audit["failure_fingerprint_count"] == 1
    assert audit["repair_required_count"] == 2
    assert audit["repair_closed_count"] == 0

    _close_validated_repair(
        coordinator,
        progress,
        tmp_path=tmp_path,
        slot="2026-08-08T08:00+08:00",
    )
    clock.value = datetime.fromisoformat("2026-08-08T09:30:00+08:00")

    narrow_surfaces = []

    def clean_after_matching_closure(surface):
        nonlocal calls
        calls += 1
        narrow_surfaces.append(surface)
        return {"status": "no_update"}

    third = coordinator.run(
        [{
            "name": "lv_text_image",
            "run": generic_wait_that_must_not_run,
            "narrow_resume": clean_after_matching_closure,
        }]
    )

    assert calls == 2
    assert narrow_surfaces == ["lv_text_image:identity-1"]
    assert third["health"] == "healthy"
    assert coordinator.audit()["repair_closed_count"] == 1


def test_repeated_source_acquisition_stall_requests_internal_repair(tmp_path):
    clock = Clock("2026-07-27T14:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    notices = []
    calls = 0

    def waiting():
        nonlocal calls
        calls += 1
        return {
            "status": "waiting",
            "waiting_count": 1,
            "waiting_items": [{
                "identity": "identity-1",
                "version_key": "version-1",
                "stage": "source_acquisition",
            }],
        }

    service.run(
        [{"name": "subscription_video", "run": waiting}],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )
    clock.value = datetime.fromisoformat("2026-07-27T15:00:00+08:00")
    result = service.run(
        [{"name": "subscription_video", "run": waiting}],
        blocker_sender=lambda title, body: notices.append((title, body)),
    )

    assert calls == 1
    assert result["health"] == "degraded"
    assert result["source_results"][0]["repair_required"] is True
    assert result["source_results"][0]["user_action_required"] is False
    assert notices == []
    stalled = [
        row
        for row in service.events()
        if row["event"] == "source_acquisition_stalled"
    ]
    assert stalled == []


def test_source_classifier_promotes_provider_transfer_rejection_to_blocker():
    runner = _classified_source(
        "subscription_video",
        lambda: (_ for _ in ()).throw(
            EnrichmentError(
                "Lv cloud transfer was rejected by provider"
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == (
        "lv-cloud-transfer-provider-rejected"
    )
    assert "/课程/自己的课/吕晓彤" in captured.value.action


def test_source_classifier_promotes_opencli_login_to_blocker():
    runner = _classified_source(
        "subscription_video",
        lambda: (_ for _ in ()).throw(
            EnrichmentError("OpenCLI login is required")
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == "subscription_video-opencli-login"
    assert "重新登录百度网盘" in captured.value.action


def test_source_classifier_promotes_wechat_opencli_captcha_to_blocker():
    runner = _classified_source(
        "wechat_official_accounts",
        lambda: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "wechat_official_captcha_required",
                category="user_action",
                code="wechat_official_captcha_required",
                stage="wechat_official_opencli",
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == "wechat-official-opencli-captcha"
    assert "现有 OpenCLI Edge 会话" in captured.value.action
    assert "循环重试" in captured.value.action


def test_source_classifier_promotes_wechat_comment_auth_to_blocker():
    runner = _classified_source(
        "wechat_official_accounts",
        lambda: (_ for _ in ()).throw(
            EnrichmentDiagnosticError(
                "wechat_official_comment_authentication_required",
                category="user_action",
                code="wechat_official_comment_authentication_required",
                stage="wechat_official_validation",
            )
        ),
    )

    with pytest.raises(UserActionBlocker) as captured:
        runner()

    assert captured.value.blocker_key == (
        "wechat-official-comment-authentication"
    )
    assert "评论区" in captured.value.action
    assert "remote writer" in captured.value.action


def test_status_classifies_legacy_retryable_failure_as_degraded(tmp_path):
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-07-27T14:00:00+08:00"),
    )
    service.output_dir.mkdir(parents=True)
    service._append("sweep_started", slot="2026-07-27T14:00+08:00")
    service._append(
        "source_retryable_failure",
        slot="2026-07-27T14:00+08:00",
        source="lv_text_image",
        error_type="TransientSourceError",
    )
    service._append(
        "source_completed",
        slot="2026-07-27T14:00+08:00",
        source="lv_text_image",
        result={"status": "waiting", "retryable": True},
        coordinator_source_video_bytes=0,
    )
    service._append(
        "sweep_completed",
        slot="2026-07-27T14:00+08:00",
        status="completed",
        source_count=1,
        coordinator_source_video_bytes=0,
    )

    status = service.status()

    assert status["status"] == "degraded"
    assert status["last_sweep"]["source_states"][0]["failure"]["code"] == (
        "progress_record_missing"
    )


def test_latest_lv_video_goal_requires_matching_version_and_report_receipt(
    tmp_path,
):
    video_output = tmp_path / "videos"
    video_output.mkdir()
    (video_output / "manifest.json").write_text(
        json.dumps({
            "items": {
                "latest": {
                    "author": "吕晓彤",
                    "identity": "latest",
                    "media_type": "video",
                    "modified_at": 200,
                    "name": "底层逻辑7月29日.mp4",
                    "present": True,
                    "version_key": "version-2",
                    "work_eligible": True,
                },
                "older": {
                    "author": "吕晓彤",
                    "identity": "older",
                    "media_type": "video",
                    "modified_at": 100,
                    "name": "7月20日.mp4",
                    "present": True,
                    "version_key": "version-1",
                    "work_eligible": False,
                },
            },
        }),
        encoding="utf-8",
    )

    pending = _latest_lv_video_goal(video_output, [])

    assert pending == {
        "status": "pending",
        "success": False,
        "stage": "source_acquisition",
        "identity": "latest",
        "version_key": "version-2",
        "name": "底层逻辑7月29日.mp4",
        "modified_at": 200,
    }

    (video_output / "claims").mkdir()
    (video_output / "claims" / "lv_transfer_version-2.json").write_text(
        json.dumps({
            "status": "waiting_cloud_transfer_receipt",
            "source_identity": "latest",
            "source_version_key": "version-2",
            "trigger_attempt": 2,
            "triggered_at": "2026-07-30T09:41:06+08:00",
            "next_poll_not_before": "2026-07-30T10:11:06+08:00",
            "reconciliation_status": "exact_private_copy_absent",
        }),
        encoding="utf-8",
    )

    processing = _latest_lv_video_goal(video_output, [])

    assert processing["status"] == "processing"
    assert processing["stage"] == "cloud_transfer_confirmation"
    assert processing["transfer_status"] == (
        "waiting_cloud_transfer_receipt"
    )
    assert processing["trigger_attempt"] == 2
    assert processing["next_poll_not_before"] == (
        "2026-07-30T10:11:06+08:00"
    )

    (video_output / "claims" / "lv_transfer_version-2.json").write_text(
        json.dumps({
            "status": "blocked",
            "stage": "cloud_transfer_confirmation",
            "source_identity": "latest",
            "source_version_key": "version-2",
            "trigger_attempt": 2,
            "blocker_key": "lv-cloud-transfer-not-materialized",
            "failure_reason": (
                "two confirmed transfer attempts produced no exact private copy"
            ),
            "reconciliation_status": (
                "exact_private_copy_absent_after_bounded_retry"
            ),
            "blocked_at": "2026-07-30T10:11:17+08:00",
        }),
        encoding="utf-8",
    )

    blocked = _latest_lv_video_goal(video_output, [])

    assert blocked["status"] == "blocked"
    assert blocked["success"] is False
    assert blocked["user_action_required"] is True
    assert blocked["blocker_key"] == (
        "lv-cloud-transfer-not-materialized"
    )
    assert blocked["reconciliation_status"] == (
        "exact_private_copy_absent_after_bounded_retry"
    )

    succeeded = _latest_lv_video_goal(
        video_output,
        [{
            "event": "source_completed",
            "slot": "2026-07-30T07:00+08:00",
            "result": {
                "events": [{
                    "kind": "source_event",
                    "event_id": "latest",
                    "source_binding": {
                        "source_identity": "latest",
                        "publication_version": "version-2",
                    },
                    "gray_report": {
                        "status": "published",
                        "receipt": "receipt-1",
                        "detail_url": "https://report.example/latest",
                    },
                }],
            },
        }],
    )

    assert succeeded["status"] == "succeeded"
    assert succeeded["success"] is True
    assert succeeded["analysis_status"] == "completed"
    assert succeeded["report_status"] == "published"
    assert succeeded["report_receipt"] == "receipt-1"
    assert succeeded["report_url"] == "https://report.example/latest"


def test_latest_lv_video_goal_rejects_report_for_stale_version(tmp_path):
    video_output = tmp_path / "videos"
    video_output.mkdir()
    (video_output / "manifest.json").write_text(
        json.dumps({
            "items": {
                "latest": {
                    "author": "吕晓彤",
                    "identity": "latest",
                    "media_type": "video",
                    "modified_at": 200,
                    "name": "底层逻辑7月29日.mp4",
                    "present": True,
                    "version_key": "version-2",
                    "work_eligible": True,
                },
            },
        }),
        encoding="utf-8",
    )
    events = [{
        "event": "source_completed",
        "slot": "2026-07-29T23:00+08:00",
        "result": {
            "events": [{
                "kind": "source_event",
                "event_id": "latest",
                "source_binding": {
                    "source_identity": "latest",
                    "publication_version": "version-1",
                },
                "gray_report": {
                    "status": "published",
                    "receipt": "old-receipt",
                    "detail_url": "https://report.example/old",
                },
            }],
        },
    }]

    result = _latest_lv_video_goal(video_output, events)

    assert result["status"] == "pending"
    assert result["success"] is False


def test_latest_lv_video_goal_recovers_from_bound_decision_result(tmp_path):
    video_output = tmp_path / "videos"
    video_output.mkdir()
    result_path = video_output / "latest-decision.json"
    result_path.write_text(
        json.dumps({
            "items": [{
                "daily_terminal": {
                    "kind": "source_event",
                    "event_id": "latest",
                    "source_binding": {
                        "source_identity": "latest",
                        "publication_version": "version-2",
                    },
                    "gray_report": {
                        "status": "published",
                        "receipt": "receipt-recovered",
                        "detail_url": "https://report.example/recovered",
                    },
                },
            }],
        }),
        encoding="utf-8",
    )
    result_sha256 = hashlib.sha256(result_path.read_bytes()).hexdigest()
    (video_output / "manifest.json").write_text(
        json.dumps({
            "items": {
                "latest": {
                    "author": "吕晓彤",
                    "identity": "latest",
                    "media_type": "video",
                    "modified_at": 200,
                    "name": "底层逻辑7月29日.mp4",
                    "present": True,
                    "version_key": "version-2",
                    "completed_version_key": "version-2",
                    "decision_result_path": str(result_path),
                    "decision_result_sha256": result_sha256,
                    "work_eligible": False,
                },
            },
        }),
        encoding="utf-8",
    )

    goal = _latest_lv_video_goal(video_output, [])

    assert goal["status"] == "succeeded"
    assert goal["success"] is True
    assert goal["report_receipt"] == "receipt-recovered"
    assert goal["report_url"] == "https://report.example/recovered"
    assert goal["coordinator_slot"] == (
        "recovered_from_decision_result"
    )


def test_triggered_viewpoint_evaluation_appends_without_event_side_effects(
    tmp_path,
):
    publication_id = publication_id_for_source(
        adapter="subscription_video",
        source_identity="lucifer-episode-1",
    )
    report_id_value = report_id(publication_id)
    source_binding = {
        "publication_id": publication_id,
        "publication_version": "episode-v1",
        "evidence_sha256": "a" * 64,
        "decision_result_sha256": "b" * 64,
        "extraction_contract_version": "kol-intelligence-v1",
    }
    refs = [{"claim_id": "claim-1", "excerpt": "至少保留一半现金"}]
    viewpoint_id_value = viewpoint_id(
        report_id_value,
        "cash-boundary",
        refs,
    )
    viewpoint = build_record(
        kind="viewpoint",
        record_id_value=viewpoint_id_value,
        idempotency_key="put-viewpoint",
        created_at="2026-07-20T00:00:00Z",
        source_binding=source_binding,
        payload={
            "viewpoint_id": viewpoint_id_value,
            "report_id": report_id_value,
            "kol_id": "kol-lucifer",
            "local_thesis_id": "cash-boundary",
            "subject": "现金仓位边界",
            "stance": "至少保留一半现金等待更好赔率",
            "source_published_at": "2026-07-20T07:30:00+08:00",
            "evidence_refs": refs,
        },
    )
    report = build_record(
        kind="report",
        record_id_value=report_id_value,
        idempotency_key="put-report",
        created_at="2026-07-20T00:00:00Z",
        source_binding=source_binding,
        payload={
            "report_id": report_id_value,
            "report_kind": "publication_event",
            "kol_id": "kol-lucifer",
            "author": "路西法",
            "source": "订阅直播",
            "title": "现金边界与等待赔率",
            "summary": "至少保留一半现金，等待风险资产赔率改善。",
            "source_published_at": "2026-07-20T07:30:00+08:00",
            "media_types": ["video"],
            "source_parts": [],
            "report_format": "markdown",
            "report_body": "# 核心判断\n\n至少保留一半现金。",
            "viewpoint_ids": [viewpoint_id_value],
            "alert_eligible": False,
            "alert_reason": "historical_initialization_no_alert",
            "reader_insight": {"status": "useful", "reason": "长期仓位边界"},
        },
    )

    candidate = build_triggered_evaluation_candidate(
        {
            "report": report,
            "records": [report, viewpoint],
            "content_sha256": report["content_sha256"],
        },
        {
            "trigger": "material_fact_change",
            "viewpoint_id": viewpoint_id_value,
            "status": "uncertain",
            "as_of": "2026-07-27T15:00:00+08:00",
            "evaluated_at": "2026-07-27T15:01:00+08:00",
            "basis": "新一期节目仍强调防守，但没有重申精确的一半现金比例。",
            "confidence": "medium",
            "uncertainties": ["缺少下一期完整仓位表。"],
            "trading_applicability": {
                "scope": "not_book_b_short_term",
                "utility": "not_applicable",
                "priority": 0,
                "valid_until": None,
                "reason": "长期现金边界不直接改变本次短线决策。",
            },
        },
    )
    kinds = [row["kind"] for row in candidate["records"]]
    evaluation = next(
        row for row in candidate["records"]
        if row["kind"] == "viewpoint_evaluation"
        and row["record_id"] == candidate["metadata"]["evaluation_id"]
    )

    assert kinds.count("report") == 1
    assert kinds.count("viewpoint") == 1
    assert kinds.count("viewpoint_evaluation") == 1
    assert evaluation["created_at"] == "2026-07-27T07:01:00Z"
    assert evaluation["payload"]["as_of"] == "2026-07-27T07:00:00Z"
    assert evaluation["payload"]["evaluated_at"] == "2026-07-27T07:01:00Z"
    assert evaluation["payload"]["trading_applicability"]["scope"] == (
        "not_book_b_short_term"
    )
    assert candidate["metadata"]["notification_claim_authorized"] is False
    assert candidate["metadata"]["book_kol_us_replay_authorized"] is False
    terminal = triggered_evaluation_terminal(
        candidate,
        {
            "completed": True,
            "publish_receipt": {
                "recordState": "published",
                "detailUrl": "https://reader.example/kol/lucifer-episode-1",
            },
        },
    )
    assert terminal["history_preserved"] is True
    assert terminal["current_projection_order_preserved"] is True
    service = DailyCoordinator(
        tmp_path / "daily",
        now=Clock("2026-07-27T15:00:00+08:00"),
    )
    service.run(
        [{
            "name": "viewpoint_maintenance",
            "run": lambda: {
                "status": "completed",
                "events": [terminal],
            },
        }]
    )
    assert service.audit()["viewpoint_evaluation_count"] == 1
    assert service.audit()["reminder_count"] == 0
    assert service.audit()["book_trade_count"] == 0


def test_classification_backfill_skips_legacy_trading_source_packet(
    tmp_path,
    monkeypatch,
):
    output_dir = tmp_path / "daily"
    trigger_dir = output_dir / "viewpoint_triggers"
    trigger_dir.mkdir(parents=True)
    (trigger_dir / "classification.json").write_text(
        json.dumps({
            "operation": "classification_backfill",
            "report_id": "kr_fixture",
            "viewpoint_id": "vp_fixture",
        }),
        encoding="utf-8",
    )
    candidate = {
        "publication_key": "viewpoint-maintenance:ve_fixture",
        "records": [],
        "publish_request": {},
        "metadata": {"evaluation_id": "ve_fixture"},
    }
    state = {"completed": True}

    class FakePublications:
        def prepare(self, *args, **kwargs):
            return None

        def run(self, *args, **kwargs):
            return state

    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(output_dir=output_dir)
    runtime.publications = FakePublications()
    runtime._lianghui_client = lambda: object()
    runtime.prepare_trading_sources = lambda _state: pytest.fail(
        "classification backfill must not create a legacy source packet"
    )
    monkeypatch.setattr(
        kol_daily_script,
        "read_published_publication",
        lambda *_args, **_kwargs: {"report": {}, "records": []},
    )
    monkeypatch.setattr(
        kol_daily_script,
        "build_classification_backfill_candidate",
        lambda *_args, **_kwargs: candidate,
    )
    monkeypatch.setattr(
        kol_daily_script,
        "triggered_evaluation_terminal",
        lambda *_args, **_kwargs: {"evaluation_id": "ve_fixture"},
    )

    assert runtime.viewpoints() == {
        "status": "completed",
        "events": [{"evaluation_id": "ve_fixture"}],
    }


def test_classification_backfill_refines_incomplete_short_term_viewpoint():
    publication_id = publication_id_for_source(
        adapter="xiaocao_live", source_identity="legacy-short-term"
    )
    report_id_value = report_id(publication_id)
    source_binding = {
        "publication_id": publication_id,
        "publication_version": "legacy-v1",
        "evidence_sha256": "a" * 64,
        "decision_result_sha256": "b" * 64,
        "extraction_contract_version": "kol-intelligence-v1",
    }
    report = build_record(
        kind="report",
        record_id_value=report_id_value,
        idempotency_key="put-report",
        created_at="2026-09-14T12:00:00Z",
        source_binding=source_binding,
        payload={
            "report_id": report_id_value,
            "report_kind": "publication_event",
            "kol_id": "kol-xiaocao",
            "author": "小草",
            "source": "直播",
            "title": "小草：主跌环境的风险边界",
            "summary": "主跌环境先控制风险暴露。",
            "source_published_at": "2026-09-14T12:00:00Z",
            "media_types": ["video"],
            "source_parts": [],
            "report_format": "markdown",
            "report_body": "# 风险边界\n\n主跌环境先控制风险暴露。",
            "viewpoint_ids": [],
            "alert_eligible": False,
            "alert_reason": "历史维护不补发提醒。",
            "reader_insight": {"status": "useful", "reason": "短线风险边界。"},
        },
    )
    refs = [{"claim_id": "risk", "excerpt": "主跌环境先控制风险暴露。"}]
    legacy_viewpoint_id = viewpoint_id(report_id_value, "risk-boundary", refs)
    legacy_viewpoint = build_record(
        kind="viewpoint",
        record_id_value=legacy_viewpoint_id,
        idempotency_key="put-viewpoint",
        created_at="2026-09-14T12:00:00Z",
        source_binding=source_binding,
        payload={
            "viewpoint_id": legacy_viewpoint_id,
            "report_id": report_id_value,
            "kol_id": "kol-xiaocao",
            "local_thesis_id": "risk-boundary",
            "subject": "主跌环境的风险暴露",
            "stance": "主跌环境先空仓或轻仓，等待赚钱效应恢复。",
            "source_published_at": "2026-09-14T12:00:00Z",
            "horizon": "直到环境重新转强",
            "evidence_refs": refs,
        },
    )
    report["payload"]["viewpoint_ids"] = [legacy_viewpoint_id]
    report["content_sha256"] = record_content_sha256(report)
    request = {
        "operation": "classification_backfill",
        "trigger": "user_request",
        "report_id": report_id_value,
        "viewpoint_id": legacy_viewpoint_id,
        "status": "current",
        "as_of": "2026-09-14T12:00:00Z",
        "evaluated_at": "2026-09-21T04:30:00Z",
        "basis": "保留原判断，只补齐短线适用性结构。",
        "confidence": "medium",
        "uncertainties": ["本次没有刷新行情。"],
        "trading_applicability": {
            "scope": "book_b_short_term",
            "utility": "risk_constraint",
            "priority": 5,
            "valid_until": "2026-09-22T07:00:00Z",
            "reason": "该观点直接约束短线风险暴露。",
        },
        "refinement": {
            "triggers": ["环境评分仍为主跌。"],
            "falsifiers": ["环境与赚钱效应持续恢复。"],
            "uncertainties": ["原来源没有量化仓位上限。"],
        },
    }
    candidate = build_classification_backfill_candidate(
        {"report": report, "records": [report, legacy_viewpoint]},
        request,
    )

    records = candidate["records"]
    refined = [
        row for row in records
        if row["kind"] == "viewpoint"
        and row["record_id"] != legacy_viewpoint_id
    ]
    evaluations = [row for row in records if row["kind"] == "viewpoint_evaluation"]
    relations = [row for row in records if row["kind"] == "viewpoint_relation"]
    assert len(refined) == 1
    assert len(evaluations) == 2
    assert len(relations) == 1
    assert relations[0]["payload"]["relation_type"] == "refines"
    old_evaluation = next(
        row for row in evaluations
        if row["payload"]["viewpoint_id"] == legacy_viewpoint_id
    )
    new_evaluation = next(
        row for row in evaluations
        if row["payload"]["viewpoint_id"] == refined[0]["record_id"]
    )
    assert old_evaluation["payload"]["trading_applicability"]["scope"] == (
        "not_book_b_short_term"
    )
    assert new_evaluation["payload"]["trading_applicability"]["scope"] == (
        "book_b_short_term"
    )
    assert candidate["publish_request"]["report_id"] == report["record_id"]
    published_report = next(
        row for row in records if row["kind"] == "report"
    )
    replay = build_classification_backfill_candidate(
        {"report": published_report, "records": records},
        request,
    )
    assert replay["already_published"] is True
    assert replay["publication_key"] == candidate["publication_key"]
    assert replay["records"] == records


def test_classification_backfill_corrects_only_reviewed_author_pronouns():
    report = {
        "payload": {
            "author": "吕晓彤",
            "title": "吕晓彤：杠杆产品风险",
            "summary": "长期配置边界。",
            "report_body": "她反对长期持有；她认为非杠杆行业ETF更合适。",
        }
    }

    assert _reviewed_author_pronoun_updates(
        report, {"correct_reviewed_author_pronouns": True}
    ) == {
        "report_body": "他反对长期持有；他认为非杠杆行业ETF更合适。"
    }
    assert _reviewed_author_pronoun_updates(report, {}) == {}

    assert _reviewed_author_pronoun_updates(
        {
            "payload": {
                "author": "路西法",
                "title": "执行边界",
                "summary": "系统只解释边界。",
                "report_body": "纸面no_trade，家庭消息suppressed。",
            }
        },
        {
            "reviewed_report_copy_replacements": {
                "no_trade": "不交易",
                "suppressed": "不发送",
            }
        },
    ) == {"report_body": "纸面不交易，家庭消息不发送。"}


def test_initial_projection_backfills_report_only_history_without_side_effects(
    tmp_path,
):
    publication_id = publication_id_for_source(
        adapter="wechat_official_account",
        source_identity="wechat-official-existing",
    )
    report_id_value = report_id(publication_id)
    evidence_path = tmp_path / "evidence.md"
    evidence_path.write_text(
        "# 来源证据\n\n行业景气仍需订单和利润验证。\n",
        encoding="utf-8",
    )
    evidence_sha256 = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    source_binding = {
        "publication_id": publication_id,
        "publication_version": "article-v1",
        "evidence_sha256": evidence_sha256,
        "decision_result_sha256": "b" * 64,
        "extraction_contract_version": "kol-intelligence-v1",
    }
    report = build_record(
        kind="report",
        record_id_value=report_id_value,
        idempotency_key="put-existing-report",
        created_at="2026-08-04T08:00:00Z",
        source_binding=source_binding,
        payload={
            "report_id": report_id_value,
            "report_kind": "publication_event",
            "kol_id": "kol-example",
            "author": "示例达人",
            "source": "微信公众号",
            "title": "示例达人：行业景气判断",
            "summary": "作者认为行业景气仍需订单和利润验证。",
            "source_published_at": "2026-08-04T08:00:00Z",
            "media_types": ["text"],
            "source_parts": [],
            "report_format": "markdown",
            "report_body": "# 核心判断\n\n行业景气仍需订单和利润验证。",
            "viewpoint_ids": [],
            "alert_eligible": False,
            "alert_reason": "历史文章只归档，不补发即时提醒。",
            "reader_insight": {
                "status": "useful",
                "reason": "包含可持续复核的行业判断。",
            },
        },
    )
    request = {
        "operation": "initial_projection",
        "trigger": "user_request",
        "report_id": report_id_value,
        "evidence_path": str(evidence_path),
        "evidence_sha256": evidence_sha256,
        "claims": [{
            "claim_id": "industry-profit-check",
            "quote": "行业景气仍需订单和利润验证。",
        }],
        "report_copy": {
            "title": "示例达人：行业景气需要订单与利润确认",
            "summary": "这是一条需要持续核对订单和利润的行业判断。",
            "report_body": (
                "# 行业景气的验证条件\n\n"
                "行业景气仍需订单和利润共同验证。"
            ),
        },
        "longitudinal_projection": {
            "status": "promoted",
            "reason": "主张有明确对象和验证条件。",
            "evaluated_at": "2026-08-05T18:20:00+08:00",
            "viewpoints": [{
                "local_thesis_id": "industry-profit-check",
                "subject": "行业景气与利润兑现",
                "stance": "行业景气能否延续，需要订单增长和利润兑现共同确认。",
                "horizon": "未来数周至一个季度",
                "reasoning": "订单只代表需求线索，最终仍需利润质量验证。",
                "evidence_refs": [{
                    "claim_id": "industry-profit-check",
                    "excerpt": "行业景气仍需订单和利润验证。",
                }],
                "evaluation": {
                    "status": "uncertain",
                    "basis": "来源观点清晰，但尚缺后续订单与利润数据。",
                    "uncertainties": ["等待下一期经营数据。"],
                    "trading_applicability": {
                        "scope": "not_book_b_short_term",
                        "utility": "not_applicable",
                        "priority": 0,
                        "valid_until": None,
                        "reason": "数周到季度的行业验证不直接进入短线决策。",
                    },
                },
            }],
        },
    }

    candidate = build_initial_projection_candidate(
        {"report": report, "records": [report]},
        request,
    )
    records = candidate["records"]
    updated_report = next(row for row in records if row["kind"] == "report")
    viewpoints = [row for row in records if row["kind"] == "viewpoint"]
    evaluations = [
        row for row in records if row["kind"] == "viewpoint_evaluation"
    ]
    assert len(viewpoints) == 1
    assert len(evaluations) == 1
    assert updated_report["payload"]["viewpoint_ids"] == [
        viewpoints[0]["record_id"]
    ]
    assert updated_report["payload"]["title"] == (
        "示例达人：行业景气需要订单与利润确认"
    )
    assert updated_report["payload"]["summary"] == (
        "这是一条需要持续核对订单和利润的行业判断。"
    )
    assert updated_report["payload"]["report_body"].startswith(
        "# 行业景气的验证条件"
    )
    assert updated_report["payload"]["alert_eligible"] is False
    assert candidate["metadata"]["report_copy_corrected"] is True
    assert candidate["publication_key"].startswith("viewpoint-projection:")
    uncorrected = build_initial_projection_candidate(
        {"report": report, "records": [report]},
        {
            key: value
            for key, value in request.items()
            if key != "report_copy"
        },
    )
    assert uncorrected["publication_key"] != candidate["publication_key"]
    assert candidate["publish_request"]["expected_content_sha256"] == (
        report["content_sha256"]
    )
    terminal = initial_projection_terminal(
        candidate,
        {
            "completed": True,
            "publish_receipt": {
                "recordState": "published",
                "detailUrl": "https://reader.example/kol/example",
            },
        },
    )
    assert terminal["viewpoint_count"] == 1
    assert terminal["alert"]["status"] == "not_created"
    assert terminal["book_kol_us"]["status"] == "not_created"


def test_initial_projection_rejects_report_copy_side_effect_fields(tmp_path):
    evidence_path = tmp_path / "evidence.md"
    evidence_path.write_text("行业景气仍需验证。\n", encoding="utf-8")
    evidence_sha256 = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    publication_id = publication_id_for_source(
        adapter="wechat_official_account",
        source_identity="report-copy-side-effect-rejected",
    )
    report_id_value = report_id(publication_id)
    source_binding = {
        "publication_id": publication_id,
        "publication_version": "article-v1",
        "evidence_sha256": evidence_sha256,
        "decision_result_sha256": "b" * 64,
        "extraction_contract_version": "kol-intelligence-v1",
    }
    report = build_record(
        kind="report",
        record_id_value=report_id_value,
        idempotency_key="put-existing-report",
        created_at="2026-08-04T08:00:00Z",
        source_binding=source_binding,
        payload={
            "report_id": report_id_value,
            "report_kind": "publication_event",
            "kol_id": "kol-example",
            "author": "示例达人",
            "source": "微信公众号",
            "title": "原报告",
            "summary": "原摘要",
            "source_published_at": "2026-08-04T08:00:00Z",
            "media_types": ["text"],
            "source_parts": [],
            "report_format": "markdown",
            "report_body": "# 原报告\n\n原正文。",
            "viewpoint_ids": [],
            "alert_eligible": False,
            "alert_reason": "历史文章只归档，不补发即时提醒。",
            "reader_insight": {
                "status": "useful",
                "reason": "仍有检索价值。",
            },
        },
    )
    request = {
        "operation": "initial_projection",
        "trigger": "user_request",
        "report_id": report_id_value,
        "evidence_path": str(evidence_path),
        "evidence_sha256": evidence_sha256,
        "claims": [{
            "claim_id": "industry-check",
            "quote": "行业景气仍需验证。",
        }],
        "report_copy": {
            "title": "修订报告",
            "summary": "修订摘要",
            "report_body": "# 修订报告\n\n修订正文。",
            "alert_eligible": True,
        },
        "longitudinal_projection": {
            "status": "promoted",
            "reason": "观点可持续复核。",
            "evaluated_at": "2026-08-05T18:20:00+08:00",
            "viewpoints": [{
                "local_thesis_id": "industry-check",
                "subject": "行业景气",
                "stance": "行业景气仍需后续数据验证。",
                "horizon": "未来数周",
                "reasoning": "来源给出了持续验证边界。",
                "evidence_refs": [{
                    "claim_id": "industry-check",
                    "excerpt": "行业景气仍需验证。",
                }],
                "evaluation": {
                    "status": "uncertain",
                    "basis": "尚缺后续数据。",
                    "trading_applicability": {
                        "scope": "not_book_b_short_term",
                        "utility": "not_applicable",
                        "priority": 0,
                        "valid_until": None,
                        "reason": "未来数周的行业观点不直接进入短线决策。",
                    },
                },
            }],
        },
    }

    with pytest.raises(DailyError, match="report copy fields"):
        build_initial_projection_candidate(
            {"report": report, "records": [report]},
            request,
        )


def test_viewpoint_maintenance_uses_lianghui_evaluation_statuses():
    assert "expired" in VIEWPOINT_EVALUATION_STATUSES
    assert "changed" not in VIEWPOINT_EVALUATION_STATUSES


def test_replayed_terminal_receipt_is_recorded_once_across_hourly_slots(
    tmp_path,
):
    clock = Clock("2026-07-27T15:00:00+08:00")
    service = DailyCoordinator(tmp_path / "daily", now=clock)
    event = {
        "kind": "viewpoint_evaluation",
        "event_id": "ve-recovered-after-receipt",
        "trigger": "due_horizon",
        "gray_publication": {
            "status": "published",
            "detail_url": "https://reader.example/kol/recovered",
        },
        "history_preserved": True,
        "current_projection_order_preserved": True,
        "alert": {"status": "not_created"},
        "book_kol_us": {"status": "not_created"},
        "coordinator_source_video_bytes": 0,
    }
    source = {
        "name": "viewpoint_maintenance",
        "run": lambda: {"status": "completed", "events": [event]},
    }

    first = service.run([source])
    clock.value = datetime.fromisoformat("2026-07-27T16:00:00+08:00")
    replay = service.run([source])

    assert first["silent"] is False
    assert replay["silent"] is True
    replay_source = replay["source_results"][0]
    assert replay_source["name"] == "viewpoint_maintenance"
    assert replay_source["status"] == "no_update"
    assert replay_source["replayed_terminal_count"] == 1
    assert WriterProgress.from_dict(
        replay_source["writer_progress"]
    ).status == "terminal"
    assert service.audit()["viewpoint_evaluation_count"] == 1


def test_legacy_explicit_source_handoff_remains_ordered_for_reconciliation(tmp_path):
    order = []
    for identity in ("first", "second"):
        pipeline = DailyPublicationPipeline(
            _DelegatePipeline(order), ledger=PublicationLedger(tmp_path / "pub"),
            client=_PublicationClient(order),
            context=DailyPublicationContext(
                adapter="xiaocao_live", source_identity=identity,
                publication_version="v1", kol_id="kol-xiaocao", source="小草直播",
                source_published_at="2026-07-27T09:30:00+08:00",
                media_types=("video",), source_parts=(),
            ),
        )
        pipeline.source_preparation = lambda state: order.append("prepared")
        result = pipeline.process(_publication_bundle())
        pipeline.deliver_wechat(result, sender=lambda *_: {"wecom": "ok"})
    assert order == ["gray", "book", "alert", "prepared"] * 2


@pytest.mark.parametrize("retained_count", [1, 2])
def test_subscription_video_source_resume_reuses_retained_bundle_without_scan(
    tmp_path, monkeypatch, retained_count,
):
    root = tmp_path / "videos"
    evidence = tmp_path / "transcript.txt"
    evidence.write_text("complete source", encoding="utf-8")
    items = []
    for index in range(retained_count):
        item = {"identity": str(index + 1) * 64, "version_key": str(index + 3) * 64,
                "source": "source", "author": "author"}
        items.append(item)
        artifact = root / "artifacts" / item["version_key"]
        artifact.mkdir(parents=True)
        request = {"event": "subscription_video_analysis_input_required",
                   "source_identity": item["identity"], "source_version_key": item["version_key"],
                   "source": item["source"], "author": item["author"],
                   "evidence_path": str(evidence),
                   "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                   "artifact_dir": str(artifact)}
        (artifact / "analysis_request.json").write_text(json.dumps(request), encoding="utf-8")
        (artifact / "validated_bundle.json").write_text("{}", encoding="utf-8")

    class Service:
        def __init__(self, *args, **kwargs):
            pass

        def pending_items(self):
            return items + [{"identity": "historical-uncertain", "version_key": "no-bundle"}]

    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService", Service)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(video_output_dir=root, config=tmp_path / "private.yaml")
    calls = []
    runtime.videos = lambda **kwargs: calls.append(kwargs) or {"status": "completed"}
    if retained_count == 2:
        with pytest.raises(DailyError, match="multiple retained"):
            runtime.videos_narrow_resume("subscription_video:source")
        assert calls == []
    else:
        assert runtime.videos_narrow_resume("subscription_video:source") == {"status": "completed"}
        assert calls == [{"only_identity": items[0]["identity"], "refresh_listing": False}]


@pytest.mark.parametrize("case", ["unique", "ambiguous", "wrong_binding", "other_rejection"])
def test_source_timeout_blocker_resume_is_exact_and_never_discovers(tmp_path, monkeypatch, case):
    root = tmp_path / "videos"
    (root / "claims").mkdir(parents=True)
    items = []
    for index in range(2 if case == "ambiguous" else 1):
        item = {"identity": str(index + 1) * 64, "version_key": str(index + 3) * 64,
                "source": kol_daily_script.LV_SOURCE, "size": 123}
        items.append(item)
        claim = {
            "source_identity": "wrong" if case == "wrong_binding" else item["identity"],
            "source_version_key": item["version_key"], "source_size": item["size"],
            "triggered_at": "2026-10-27T11:40:58+08:00",
            "provider_trigger_status": "cloud_transfer_rejected", "provider_outcome": "rejected",
            "provider_request_observed": True, "provider_response_observed": True,
            "provider_http_status": 200, "provider_errno": 4,
            "provider_message": "容量不足" if case == "other_rejection" else "请求超时，请稍后再试",
        }
        (root / "claims" / f"lv_transfer_{item['version_key']}.json").write_text(json.dumps(claim))

    class Service:
        def __init__(self, *args, **kwargs):
            pass

        def pending_items(self):
            return items

    monkeypatch.setattr(kol_daily_script, "SubscriptionVideoService", Service)
    runtime = DailyRuntime.__new__(DailyRuntime)
    runtime.args = SimpleNamespace(video_output_dir=root, config=tmp_path / "private.yaml")
    calls = []
    runtime.videos = lambda **kwargs: calls.append(kwargs) or {"status": "waiting"}
    if case in {"ambiguous", "wrong_binding"}:
        error = "multiple retained" if case == "ambiguous" else "claim binding changed"
        with pytest.raises(DailyError, match=error):
            runtime.videos_narrow_resume("subscription_video:source")
        assert calls == []
    else:
        runtime.videos_narrow_resume("subscription_video:source")
        assert calls == ([{"only_identity": items[0]["identity"], "refresh_listing": False}]
                         if case == "unique" else [{}])


@pytest.mark.parametrize('change', [None, 'hash', 'origin', 'identity', 'missing_failure', 'wrong_version', 'outside_slot', 'triggered'])
def test_source_repair_observation_binds_exact_origin_and_evidence(tmp_path, change):
    import hashlib

    service = DailyCoordinator(tmp_path / 'daily', now=Clock('2026-08-31T11:19:00+08:00'))
    service.run([{'name': 'subscription_video', 'run': lambda: {'status': 'no_update'}}])
    origin = next(row for row in reversed(service.events()) if row['event'] == 'sweep_completed')
    before = service.events()
    prior = WriterProgress.repair_required(
        item_identity='video-1',
        fingerprint=FailureFingerprint(
            adapter='subscription_video', category='provider_contract_error',
            code='cloud_transfer_pretrigger_failed', stage='cloud_transfer_confirmation',
            failure_revision='a' * 40, provider_contract_version='subscription_video_source_v1',
        ),
        repair_revision=None, affected_set_digest='b' * 64,
        claim_receipt_summary={'claim_count': 1, 'receipt_count': 0, 'uncertain_effect_count': 0},
        targeted_test_profile='kol_subscription_video_source_run',
        narrow_resume_surface='subscription_video:video-1', retryability='retryable',
    )
    evidence = {
        'source': 'subscription_video', 'item_identity': 'video-1',
        'failure_fingerprint': prior.failure_fingerprint,
        'origin_sweep_event_id': origin['event_id'], 'version_key': 'v1',
    }
    if change == 'identity':
        evidence['item_identity'] = 'other-video'
    source_root = tmp_path / 'videos'
    (source_root / 'claims').mkdir(parents=True)
    (source_root / 'manifest.json').write_text(json.dumps({'items': {'video-1': {
        'version_key': 'v2' if change == 'wrong_version' else 'v1',
    }}}))
    failure = {'event': 'subscription_video_item_failure_isolated',
        'identity': 'video-1', 'version_key': 'v1', 'claim_status': 'failed_pretrigger',
        'recorded_at': '2026-08-30T11:19:00+08:00' if change == 'outside_slot' else origin['occurred_at']}
    (source_root / 'events.jsonl').write_text('' if change == 'missing_failure' else json.dumps(failure) + '\n')
    claim = {'source_identity': 'video-1', 'source_version_key': 'v1', 'status': 'failed_pretrigger'}
    if change == 'triggered':
        claim['triggered_at'] = origin['occurred_at']
    (source_root / 'claims/lv_transfer_v1.json').write_text(json.dumps(claim))
    path = tmp_path / 'observation.json'
    path.write_text(json.dumps(evidence))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if change:
        with pytest.raises(DailyError):
            service.observe_source_repair('subscription_video', progress=prior,
                origin_sweep_event_id='0' * 64 if change == 'origin' else origin['event_id'],
                evidence_path=path, evidence_sha256='0' * 64 if change == 'hash' else digest, source_output_dir=source_root)
        assert service.events() == before
        return
    service.observe_source_repair('subscription_video', progress=prior,
        origin_sweep_event_id=origin['event_id'], evidence_path=path, evidence_sha256=digest, source_output_dir=source_root)
    assert service.events()[:len(before)] == before
    projected = service._repair_originating_sweep(service.events(), source='subscription_video', progress=prior)
    assert projected['event_id'] == origin['event_id']
    assert projected['source_states'][0]['writer_progress']['item_identity'] == 'video-1'


@pytest.mark.parametrize("bad_reply", [
    '{"checks": [], "transcript_sha256": "untrusted"}',
    '{"audit_path": "/missing/audit.json"}',
    '{"audit_path":',
    '~xiaocao_nonexistent_audit_user_20261021/audit.json',
])
def test_xiaocao_audit_reply_can_correct_path_without_restarting(
    tmp_path, monkeypatch, capsys, bad_reply,
):
    audit = tmp_path / "audit.json"
    audit.write_text('{"checks": []}', encoding="utf-8")
    request = {
        "event": "daily_xiaocao_audit_input_required",
        "capture_job_id": "exact-capture",
        "transcript_sha256": "e" * 64,
    }
    consumed = []
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        bad_reply + "\n" + json.dumps({"audit_path": str(audit)}) + "\n"
    ))
    monkeypatch.setattr(kol_daily_script, "_record_structured_input_consumption",
                        lambda req, **kw: consumed.append((req, kw)))

    assert kol_daily_script._read_agent_path(request, "audit_path") == audit
    prompts = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(prompts) == 2
    assert all(p["response_field"] == "audit_path" for p in prompts)
    assert all(p["capture_job_id"] == request["capture_job_id"] for p in prompts)
    assert all(p["transcript_sha256"] == request["transcript_sha256"] for p in prompts)
    assert prompts[-1]["input_error"] == "expected_existing_audit_path"
    assert consumed == [(request, {"field": "audit_path", "path": audit})]


@pytest.mark.parametrize("replies, expected_requests", [
    ("", 1),
    ('{"checks": []}\n' * 3, 3),
    ("\n" * 3, 3),
])
def test_xiaocao_audit_path_eof_and_exhaustion_fail_closed(
    monkeypatch, capsys, replies, expected_requests,
):
    request = {"event": "daily_xiaocao_audit_input_required"}
    consumed = []
    monkeypatch.setattr(sys, "stdin", io.StringIO(replies))
    monkeypatch.setattr(kol_daily_script, "_record_structured_input_consumption",
                        lambda *args, **kwargs: consumed.append(True))
    with pytest.raises(SemanticInputUnavailable):
        kol_daily_script._read_agent_path(request, "audit_path")
    assert len(capsys.readouterr().out.splitlines()) == expected_requests
    assert consumed == []


def test_human_wait_follows_backoff_same_capture_without_reactivation(monkeypatch, tmp_path):
    from contextlib import nullcontext
    import xiaocao.yangsheng.capture as capture
    clock = datetime(2026, 10, 26, 14, tzinfo=timezone.utc)
    calls, sleeps = [], []
    class TestDatetime(datetime):
        @classmethod
        def now(cls, tz=None): return clock
    def waiting(seconds):
        return {'waiting_items': [{'identity':'original', 'capture_job_id':'capture-original', 'stage':'human_playback', 'operator':'human', 'next_poll_not_before':(clock+timedelta(seconds=seconds)).isoformat()}]}
    results = iter([lambda: waiting(20), lambda: {'waiting_items':[{'identity':'original','capture_job_id':'capture-original','stage':'compressed_capture','status':'downloading'}]}, lambda: {'handoff_dispatched':True}])
    def poll(**kwargs):
        calls.append(kwargs)
        return next(results)()
    def sleep(seconds):
        nonlocal clock
        sleeps.append(seconds); clock += timedelta(seconds=seconds)
    monkeypatch.setattr(kol_daily_script, 'datetime', TestDatetime)
    monkeypatch.setattr(kol_daily_script, '_cloud_handoff_sleep', sleep)
    monkeypatch.setattr(capture, 'lifecycle_lease', lambda: nullcontext())
    result = kol_daily_script._follow_cloud_handoff(SimpleNamespace(xiaocao_wechat=poll), {'source_results':[dict(name='xiaocao_wechat_live', **waiting(10))]})
    assert result == {'handoff_dispatched':True}
    assert calls == [{'only_identity':'original'}]*3
    assert sleeps == [10,20,30]


def test_exact_xiaocao_repair_resume_owns_proxy_until_exit_even_on_failure(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from xiaocao.kol import human_playback
    calls=[]
    @contextmanager
    def owner(path):
        calls.append('owner_enter')
        try: yield
        finally: calls.append('owner_exit')
    class Coordinator:
        def __init__(self,*args): self.convergence=SimpleNamespace(pending_resume=self.pending)
        @contextmanager
        def _source_locked(self, source):
            calls.append(source); yield
        def pending(self,source): calls.append('pending'); return None
    monkeypatch.setattr(human_playback,'human_capture_network_owner',owner)
    monkeypatch.setattr(kol_daily_script,'DailyCoordinator',Coordinator)
    monkeypatch.setattr(kol_daily_script, '_source_repair_slot', lambda service: 'slot')
    monkeypatch.setattr(sys,'argv',['kol_daily.py','resume-source-repair','--source-adapter','xiaocao_wechat_live','--failure-fingerprint','abc','--output-dir',str(tmp_path)])
    with pytest.raises(DailyError,match='no validated narrow resume'):
        kol_daily_script.main()
    assert calls==['owner_enter','xiaocao_wechat_live','pending','owner_exit']


@pytest.mark.parametrize(("now", "runs", "slot"), [
    ("2026-11-01T06:49:59+08:00", False, None),
    ("2026-11-01T06:50:00+08:00", True, "2026-11-01T07:00+08:00"),
    ("2026-11-01T20:57:19+08:00", True, "2026-11-01T21:00+08:00"),
    ("2026-11-01T06:59:59+08:00", True, "2026-11-01T07:00+08:00"),
    ("2026-11-01T07:00:00+08:00", True, "2026-11-01T07:00+08:00"),
    ("2026-11-01T10:50:00+08:00", True, "2026-11-01T11:00+08:00"),
    ("2026-11-01T23:49:59+08:00", True, "2026-11-01T23:00+08:00"),
    ("2026-11-01T23:50:00+08:00", True, "2026-11-02T00:00+08:00"),
    ("2026-11-01T23:59:59+08:00", True, "2026-11-02T00:00+08:00"),
    ("2026-11-02T00:00:00+08:00", False, None),
])
def test_local_capture_early_window_runs_source_with_real_event_time(tmp_path, now, runs, slot):
    service = DailyCoordinator(tmp_path, now=Clock(now))
    calls = []
    result = service.run([{"name": "local", "run": lambda: calls.append("scan") or
                           {"status": "no_update"}}], allow_early_start=True)
    assert calls == (["scan"] if runs else [])
    if runs:
        rows = [json.loads(line) for line in service.events_path.read_text().splitlines()]
        assert result["slot"] == slot
        assert all(row["slot"] == slot for row in rows)
        assert all(row["occurred_at"] == now for row in rows)
    else:
        assert result["status"] == "outside_window"
        assert not service.events_path.exists()


def test_early_capture_still_honors_legacy_writer_lock(tmp_path):
    import fcntl
    service = DailyCoordinator(tmp_path, now=Clock("2026-11-01T06:50:00+08:00"))
    calls = []
    with service.legacy_lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = service.run([{"name": "local", "run": lambda: calls.append("scan")}],
                             allow_early_start=True)
    assert result["code"] == "legacy_coordinator_busy"
    assert calls == []



def test_local_capture_keeps_gate_slot_when_startup_crosses_boundary(tmp_path):
    service = DailyCoordinator(tmp_path, now=Clock("2026-11-01T07:58:00+08:00"))
    calls = []
    result = service.run([{"name": "local", "run": lambda: calls.append("scan") or
                           {"status": "no_update"}}], allow_early_start=True,
                         automation_slot_start=datetime.fromisoformat("2026-11-01T07:00:00+08:00"))
    assert calls == ["scan"]
    assert result["slot"] == "2026-11-01T07:00+08:00"
    rows = [json.loads(line) for line in service.events_path.read_text().splitlines()]
    assert all(row["slot"] == "2026-11-01T07:00+08:00" for row in rows)
    assert all(row["occurred_at"] == "2026-11-01T07:58:00+08:00" for row in rows)


def test_local_capture_keeps_admission_when_startup_crosses_midnight(tmp_path):
    service = DailyCoordinator(tmp_path, now=Clock("2026-11-02T00:00:05+08:00"))
    calls = []
    result = service.run([{"name": "local", "run": lambda: calls.append("scan") or
                           {"status": "no_update"}}], allow_early_start=True,
                         automation_slot_start=datetime.fromisoformat("2026-11-02T00:00:00+08:00"),
                         automation_acquired_at=datetime.fromisoformat("2026-11-01T23:59:59+08:00"))
    assert calls == ["scan"]
    assert result["slot"] == "2026-11-02T00:00+08:00"


def test_local_capture_rejects_acquisition_time_from_another_slot(tmp_path):
    service = DailyCoordinator(tmp_path, now=Clock("2026-11-02T00:00:05+08:00"))
    with pytest.raises(DailyError, match="acquisition time is invalid"):
        service.run([{"name": "local", "run": lambda: {"status": "no_update"}}],
                    allow_early_start=True,
                    automation_slot_start=datetime.fromisoformat("2026-11-02T00:00:00+08:00"),
                    automation_acquired_at=datetime.fromisoformat("2026-11-01T23:49:59+08:00"))


def test_remote_gate_slot_is_used_for_sequential_sweeps(tmp_path):
    clock = Clock("2026-11-01T10:57:19+08:00")
    service = DailyCoordinator(tmp_path, now=clock)
    calls = []
    source = {"name": "remote", "run": lambda: calls.append("scan") or {"status": "no_update"}}
    slot = datetime.fromisoformat("2026-11-01T11:00:00+08:00")
    first = service.run([source], automation_slot_start=slot, automation_acquired_at=clock.value)
    clock.value = datetime.fromisoformat("2026-11-01T11:00:02+08:00")
    second = service.run([source], automation_slot_start=slot, automation_acquired_at=clock.value)
    assert calls == ["scan"]
    assert first["slot"] == second["slot"] == "2026-11-01T11:00+08:00"
    assert second["source_results"][0]["resumed"] is True


def test_remote_acquisition_before_midnight_remains_admitted_after_wait(tmp_path):
    clock = Clock("2026-11-02T00:00:05+08:00")
    calls = []
    result = DailyCoordinator(tmp_path, now=clock).run(
        [{"name": "remote", "run": lambda: calls.append("scan") or {"status": "no_update"}}],
        automation_slot_start=datetime.fromisoformat("2026-11-02T00:00:00+08:00"),
        automation_acquired_at=datetime.fromisoformat("2026-11-01T23:59:59+08:00"),
    )
    assert result["slot"] == "2026-11-02T00:00+08:00"
    assert calls == ["scan"]


def test_remote_invalid_gate_binding_stops_before_mailbox(tmp_path, monkeypatch):
    monkeypatch.setenv("XIAOCAO_AUTOMATION_HOUR_START_AT", "2026-11-01T11:00:00+08:00")
    monkeypatch.setenv("XIAOCAO_AUTOMATION_ACQUIRED_AT", "2026-11-01T10:49:00+08:00")
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "run", "--output-dir", str(tmp_path)])
    monkeypatch.setattr(DailyRuntime, "mailbox", lambda self: pytest.fail("mailbox was invoked"))
    with pytest.raises(DailyError, match="acquisition time is invalid"):
        kol_daily_script.main()


def test_remote_narrow_repair_uses_gate_slot(tmp_path, monkeypatch):
    monkeypatch.setenv("XIAOCAO_AUTOMATION_HOUR_START_AT", "2026-11-01T11:00:00+08:00")
    monkeypatch.setenv("XIAOCAO_AUTOMATION_ACQUIRED_AT", "2026-11-01T10:57:19+08:00")
    service = DailyCoordinator(tmp_path, now=Clock("2026-11-01T10:58:00+08:00"))
    assert kol_daily_script._source_repair_slot(service) == "2026-11-01T11:00+08:00"


def test_invalid_gate_binding_stops_repair_before_any_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("XIAOCAO_AUTOMATION_HOUR_START_AT", "2026-11-01T11:00:00+08:00")
    monkeypatch.setenv("XIAOCAO_AUTOMATION_ACQUIRED_AT", "2026-11-01T10:49:00+08:00")
    monkeypatch.setattr(sys, "argv", ["kol_daily.py", "resume-source-repair", "--source-adapter", "xiaocao_wechat_live", "--failure-fingerprint", "abc", "--output-dir", str(tmp_path)])
    monkeypatch.setattr(kol_daily_script, "_resume_source_repair_outcome", lambda *a, **kw: pytest.fail("resume was invoked"))
    with pytest.raises(DailyError, match="acquisition time is invalid"):
        kol_daily_script.main()


def test_gate_slot_must_be_hour_aligned_in_beijing(tmp_path):
    service = DailyCoordinator(tmp_path, now=Clock("2026-11-01T10:58:00+08:00"))
    with pytest.raises(DailyError, match="Beijing hour"):
        service.run([], automation_slot_start=datetime.fromisoformat("2026-11-01T07:00:00+04:30"))


@pytest.mark.parametrize(("now", "slot"), [
    ("2026-11-01T06:55:00+08:00", "2026-11-01T07:00:00+08:00"),
    ("2026-11-02T00:00:00+08:00", "2026-11-02T00:00:00+08:00"),
])
def test_remote_gate_slot_does_not_widen_real_execution_window(tmp_path, now, slot):
    clock = Clock(now)
    calls = []
    result = DailyCoordinator(tmp_path, now=clock).run(
        [{"name": "remote", "run": lambda: calls.append("scan")}],
        automation_slot_start=datetime.fromisoformat(slot),
        automation_acquired_at=clock.value,
    )
    assert result["status"] == "outside_window"
    assert calls == []


def test_local_official_repair_uses_exact_item_without_scan(monkeypatch):
    calls=[]
    runtime=SimpleNamespace(args=SimpleNamespace(local_capture=True,source_identity='wechat-official:original'),
        wechat_official_reconcile_exact=lambda identity:calls.append(identity) or {'status':'no_update'},
        wechat_official_local=lambda:pytest.fail('must not scan official source'))
    runner=_source_cli_narrow_runner(runtime,'wechat_official_accounts')
    assert runner('wechat_official_accounts:source')['status']=='no_update'
    assert calls==['wechat-official:original']
    with pytest.raises(DailyError): runner('wechat_official_accounts:another')


def test_mailbox_response_invalid_is_agent_diagnostic(monkeypatch):
    monkeypatch.setattr(kol_daily_script,'_read_agent_json',lambda _: (_ for _ in ()).throw(DailyError('invalid JSON')))
    with pytest.raises(EnrichmentDiagnosticError) as exc:
        kol_daily_script._read_mailbox_json({'operation':'send_mailbox_message'})
    assert exc.value.diagnostic_code=='mailbox_response_invalid'
    assert exc.value.diagnostic_stage=='mailbox_response'


def test_scheduled_catalogue_queue_preserves_other_repairs_and_drains_exact_items(tmp_path):
    from xiaocao.kol.writer_progress import normalize_source_result

    root = tmp_path / "subscriptions"
    root.mkdir()
    (tmp_path / "native_share_bridge.json").write_text(json.dumps({"replay_catalog": {
        "acquisition_mode": "recorded_course", "catalogue_discovery_since": "2026-11-29",
    }}))
    source = "xiaocao_wechat_live"
    identities = ["kol-catalogue-" + n * 64 for n in "abc"]
    calls = []
    coordinator = DailyCoordinator(tmp_path / "coordinator")
    older = normalize_source_result(source, {
        "status": "waiting",
        "waiting_items": [{"identity": "kol-wechat-" + "d" * 24,
            "failure": {"category": "contract_error", "code": "unresolved_old_source",
                        "stage": "recorded_catalog", "retryable": False}}],
    }, failure_revision="a" * 40, provider_contract_version="xiaocao_writer_v1")
    assert older.status == "repair_required"
    coordinator.convergence.record(older, slot="2026-11-30T11:00:00+08:00")

    def run(surface):
        identity = surface.split(":", 1)[1]
        calls.append(identity)
        return {
            "status": "no_update", "identity": identity, "terminal_status": "completed",
            "handoff_dispatched": True, "capture_job_id": "kol-capture-" + identity[-1],
            "handoff_id": identity[-64:], "mailbox_outcome": "created",
            "mailbox_content_sha256": "e" * 64,
        }

    def inspect():
        calls.append("inspect")
        return {"status": "scanned", "catalogue_pending": identities, "catalogue_held": []}

    runtime = SimpleNamespace(
        args=SimpleNamespace(xiaocao_wechat_output_dir=root),
        xiaocao_catalogue_bound=lambda: identities[:1],
        xiaocao_catalogue_pending=inspect,
        xiaocao_wechat_narrow_resume=run,
    )
    outcome = kol_daily_script._capture_catalogue_queue(runtime, coordinator, slot="2026-11-30T11:00:00+08:00")
    assert outcome["status"] == "completed"
    assert calls == [identities[0], "inspect", *identities[1:]]
    assert coordinator.convergence.active_progress(source).item_identity == older.item_identity
    assert all(row["event"] == "catalogue_capture_progressed" for row in coordinator.events())


def test_catalogue_login_notice_can_fire_again_after_verified_session(tmp_path):
    source = "xiaocao_wechat_live"
    key = "xiaocao-recorded-course-login"
    slot = "2026-11-30T11:00:00+08:00"
    coordinator = DailyCoordinator(tmp_path)
    notices = []
    def notify():
        return coordinator.notify_user_action(source=source, blocker_key=key, action="扫码",
                                              blocker_sender=lambda *args: notices.append(args))
    assert notify()
    assert not notify()
    coordinator.clear_catalogue_login_notice(source, slot=slot)
    assert notify()
    assert len(notices) == 2
    assert any(row["event"] == "blocker_cleared" and row["slot"] == slot for row in coordinator.events())


def test_catalogue_media_resumes_a_bound_download_without_browser_login(monkeypatch):
    from xiaocao.kol import recorded_flow
    from xiaocao.kol.catalogue_source import catalogue_source

    resource = "v_6b0c3875e4b0694c5c20bf28"
    source = catalogue_source({
        "resource_id": resource, "course_id": "course_Example", "duration_seconds": 15162,
        "title": "11月29日复盘大师班直播YJ(47)-2026-11-29 21:45:04",
    }, app_id="app123", observed_at="2026-11-30T09:00:00+08:00")
    identity = source["identity"]
    item = {"identity": identity, "catalogue_source": source,
            "capture_job_id": "kol-original", "activated": True}
    monkeypatch.setattr(recorded_flow, "scan_catalogue",
                        lambda *a, **k: pytest.fail("bound media must not depend on current catalogue login"))
    runtime = kol_daily_script.DailyRuntime.__new__(kol_daily_script.DailyRuntime)
    runtime.args = SimpleNamespace(xiaocao_enrichment_session="test", opencli_profile=None)
    calls = []
    runtime._xiaocao_subscription = lambda: SimpleNamespace(
        _load=lambda: {"items": {identity: item}},
        run_once=lambda **options: calls.append(options) or {"status": "media_validated"},
    )
    assert runtime.xiaocao_catalogue_media(resource, "2026-11-29")["status"] == "media_validated"
    assert len(calls) == 1 and calls[0]["only_identity"] == identity and calls[0]["media_only"]


def test_scheduled_catalogue_finishes_handoff_with_legacy_local_media_config(tmp_path):
    root = tmp_path / "subscriptions"
    root.mkdir()
    (tmp_path / "native_share_bridge.json").write_text(json.dumps({"replay_catalog": {
        "acquisition_mode": "recorded_course", "catalogue_discovery_since": "2026-11-29",
        "catalogue_delivery_mode": "local_media",
    }}))
    identity = "kol-catalogue-" + "a" * 64
    calls = []

    capture_id = "kol-original"

    def resume(surface):
        assert surface == f"xiaocao_wechat_live:{identity}"
        calls.append("resume")
        if calls.count("resume") > 1:
            return {"status": "no_update", "identity": identity,
                    "capture_job_id": capture_id, "already_completed": True,
                    "terminal_status": "completed"}
        return {"status": "waiting", "waiting_items": [{
            "identity": identity, "capture_job_id": capture_id,
            "stage": "cloud_handoff", "status": "upload_claimed",
            "next_poll_not_before": "2026-11-30T11:00:30+08:00",
        }]}

    def handoff(actual_identity, actual_capture):
        assert (actual_identity, actual_capture) == (identity, capture_id)
        calls.append("handoff")
        return {"status": "no_update", "identity": identity,
                "capture_job_id": capture_id, "terminal_status": "completed",
                "handoff_dispatched": True, "handoff_id": "b" * 64,
                "mailbox_outcome": "created", "mailbox_content_sha256": "c" * 64}

    runtime = SimpleNamespace(
        args=SimpleNamespace(xiaocao_wechat_output_dir=root),
        xiaocao_catalogue_bound=lambda: [identity],
        xiaocao_catalogue_pending=lambda: {
            "catalogue_pending": [identity], "catalogue_held": [], "catalogue_unresolved": [],
        },
        xiaocao_catalogue_media_for_identity=lambda _: pytest.fail("scheduled capture must reach Handoff"),
        xiaocao_wechat_narrow_resume=resume,
        xiaocao_cloud_handoff=handoff,
    )
    coordinator = DailyCoordinator(tmp_path / "coordinator")
    first = kol_daily_script._capture_catalogue_queue(runtime, coordinator, slot="2026-11-30T11:00:00+08:00")
    again = kol_daily_script._capture_catalogue_queue(runtime, coordinator, slot="2026-11-30T21:00:00+08:00")
    assert first["status"] == "completed" and first["results"][0]["handoff_dispatched"]
    assert first["delivery_mode"] == "handoff"
    assert again["status"] == "no_update" and again["results"][0]["already_completed"]
    assert calls == ["resume", "handoff", "resume"]
