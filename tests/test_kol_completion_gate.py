from __future__ import annotations

import fcntl
import json
import os
from argparse import Namespace
from pathlib import Path
from time import monotonic

import pytest

from xiaocao.kol._shared import canonical_sha256
from xiaocao.kol.completion_gate import (
    AUTOMATION_ID, CONTINUATION_PREFIX, CaptureCompletionJournal, hook_result,
)
from xiaocao.kol.writer_progress import WriterProgress


EMPTY = {"claim_count": 0, "receipt_count": 0, "uncertain_effect_count": 0}
IDENTITY = "kol-original"
CAPTURE = "kol-capture"


def args(root, command="capture-xiaocao-item", identity=IDENTITY):
    return Namespace(command=command, source_identity=identity,
                     source_adapter="xiaocao_wechat_live", output_dir=root / "daily",
                     mailbox_output_dir=root / "mailbox",
                     xiaocao_wechat_output_dir=root / "subscription")


def journal(root, command="capture-xiaocao-item", identity=IDENTITY):
    j = CaptureCompletionJournal(root, "session")
    j.start(args(root, command, identity))
    return j


def wait(code="temporary_transport_error", stage="source_run"):
    return WriterProgress.wait_until(
        item_identity=IDENTITY, category="provider_wait", code=code, stage=stage,
        deadline="2099-01-01T00:00:00+08:00", attempt_budget={"attempted": 1, "maximum": 3},
        narrow_resume_surface=f"xiaocao_wechat_live:{IDENTITY}", claim_receipt_summary=EMPTY,
    ).to_dict()


def terminal(identity=IDENTITY):
    return WriterProgress.terminal(
        item_identity=identity, stage="source_run", content_terminal="no_update",
        gray_report_terminal="not_created", reminder_terminal="not_created",
        book_terminal="not_created", knowledge_terminal="not_created",
        ack_status="not_applicable", new_external_effect_count=0,
        claim_receipt_summary=EMPTY,
    ).to_dict()


def stop(root, session="session", active=False):
    return hook_result({"session_id": session, "hook_event_name": "Stop",
                        "stop_hook_active": active, "last_assistant_message": "全部完成"}, root)


def write_handoff(root):
    directory = root / "subscription"
    directory.mkdir(exist_ok=True)
    snapshot = {"job_id": "netdisk-original", "status": "video_ready",
                "video_sha256": "a" * 64, "video_size_bytes": 12345}
    capsule = {"capture_job_id": CAPTURE, "source_subscription_id": IDENTITY,
               "handoff_id": "b" * 64, "netdisk_job_id": "netdisk-original",
               "media_sha256": "a" * 64, "media_size_bytes": 12345,
               "netdisk_job_snapshot": snapshot,
               "netdisk_job_snapshot_sha256": canonical_sha256(snapshot)}
    capsule["handoff_sha256"] = canonical_sha256(capsule)
    path = directory / "capsule.json"
    path.write_text(json.dumps(capsule))
    item = {"status": "completed", "capture_job_id": CAPTURE, "handoff_path": str(path),
            "handoff_id": "b" * 64, "mailbox_message_id": "b" * 64,
            "mailbox_id": "kol.handoff", "mailbox_content_sha256": "c" * 64,
            "mailbox_readback_status": "created"}
    (directory / "manifest.json").write_text(json.dumps({"items": {IDENTITY: item}}))
    return capsule


def write_readback(root, capsule):
    from xiaocao.kol.mailbox import MailboxLedger

    MailboxLedger(root / "mailbox").append(
        "mailbox_exact_handoff_observed", operation="get_mailbox_message",
        handoff_id=capsule["handoff_id"], content_sha256="c" * 64,
        capsule_sha256=canonical_sha256(capsule), capture_job_id=CAPTURE,
        source_subscription_id=IDENTITY, media_sha256=capsule["media_sha256"],
        observed_status="pending",
    )


def test_stop_blocks_again_even_after_model_claims_completion(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": wait()})
    j.finish(2)
    assert stop(tmp_path)["decision"] == "block"
    assert stop(tmp_path, active=True)["decision"] == "block"


def test_exact_raw_handoff_closes_wait_only_with_bound_receipts(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": wait(stage="compressed_capture")})
    j.observe({"handoff_dispatched": True, "terminal_status": "completed",
               "identity": IDENTITY, "capture_job_id": CAPTURE})
    j.finish(0)
    assert stop(tmp_path)["decision"] == "block"
    capsule_body = write_handoff(tmp_path)
    assert stop(tmp_path)["decision"] == "block"  # SEND is not exact GET.
    write_readback(tmp_path, capsule_body)
    assert stop(tmp_path) == {}
    capsule = tmp_path / "subscription/capsule.json"
    value = json.loads(capsule.read_text())
    value["media_size_bytes"] += 1
    capsule.write_text(json.dumps(value))
    assert stop(tmp_path)["decision"] == "block"


def test_same_identity_terminal_replaces_surface_wait(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": wait()})
    j.observe({"writer_progress": terminal()})
    j.finish(0)
    assert stop(tmp_path) == {}


def test_other_source_terminal_does_not_hide_catalogue_gap(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": terminal("wechat_official_accounts:source")})
    j.observe({"xiaocao_catalogue": {"status": "waiting", "held": [], "results": [],
              "unresolved": [{"resource_id": "v_" + "d" * 24,
                              "reason": "catalogue detail title differs from list"}]}})
    j.finish(2)
    assert "catalogue_evidence" in stop(tmp_path)["reason"]
    again = journal(tmp_path)
    again.observe({"xiaocao_catalogue": {"status": "no_update", "held": [], "unresolved": []}})
    again.finish(0)
    assert stop(tmp_path) == {}


def test_missing_year_requires_exact_reader_diagnosis(tmp_path):
    j = journal(tmp_path)
    resource = "v_" + "d" * 24
    gap = {"resource_id": resource, "reason": "catalogue event year is not evidenced"}
    j.observe({"held": [], "unresolved": [gap]})
    j.finish(2)
    assert stop(tmp_path)["decision"] == "block"
    gap["evidence_gap"] = {"basis": "same_resource_list_detail_lack_year", "resource_id": resource,
                            "list_title": "12月2日复盘直播", "detail_file_name": "12月2日复盘直播"}
    j.observe({"held": [], "unresolved": [gap]})
    assert stop(tmp_path) == {}


def test_unclassified_failure_consumed_only_by_real_same_selector_success(tmp_path):
    j = journal(tmp_path)
    j.finish(2, disposition="exception")
    other = journal(tmp_path, identity="other")
    other.observe({"writer_progress": terminal("other")})
    other.finish(0)
    assert stop(tmp_path)["decision"] == "block"
    same = journal(tmp_path)
    same.observe({"writer_progress": terminal()})
    same.finish(0)
    assert stop(tmp_path) == {}


def test_interrupt_ignores_original_pty_tail_and_allows_new_work(tmp_path):
    j = journal(tmp_path)
    hook_result({"session_id": "session", "hook_event_name": "Interrupt"}, tmp_path)
    j.observe({"writer_progress": wait()})
    j.finish(2, disposition="exception")
    assert stop(tmp_path) == {}
    new = journal(tmp_path)
    new.observe({"writer_progress": wait()})
    new.finish(2)
    assert stop(tmp_path)["decision"] == "block"


def test_unrelated_chat_and_same_task_human_steering_preserve_responsibility(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": wait()})
    j.finish(2)
    assert stop(tmp_path, session="other") == {}
    hook_result({"session_id": "session", "hook_event_name": "UserPromptSubmit",
                 "prompt": CONTINUATION_PREFIX + "继续"}, tmp_path)
    assert stop(tmp_path)["decision"] == "block"
    hook_result({"session_id": "session", "hook_event_name": "UserPromptSubmit",
                 "prompt": "查看其他问题"}, tmp_path)
    assert stop(tmp_path)["decision"] == "block"


def test_busy_and_help_without_start_have_no_failure_responsibility(tmp_path):
    j = CaptureCompletionJournal(tmp_path, "session")
    j.finish(0)
    assert not j.path.exists()
    j.start(args(tmp_path))
    j.finish(0, disposition="source_busy")
    assert stop(tmp_path) == {}


@pytest.mark.parametrize("kind", ["continue", "human", "not_ready"])
def test_continue_blocks_and_actual_human_or_unready_boundaries_allow(tmp_path, kind):
    j = journal(tmp_path)
    if kind == "continue":
        p = WriterProgress.continue_(
            item_identity=IDENTITY, completed_stage="discovery", next_stage="capture",
            claim_receipt_summary=EMPTY).to_dict()
    elif kind == "human":
        p = WriterProgress.user_action_required(
            item_identity=IDENTITY, stage="account_login", action="请扫码登录",
            blocker_identity="login", dedup_key="login", claim_receipt_summary=EMPTY).to_dict()
    else:
        p = wait(code="replay_check_not_due")
    j.observe({"writer_progress": p})
    j.finish(2)
    assert bool(stop(tmp_path)) == (kind == "continue")


def test_wrapped_narrow_resume_is_observed(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": wait()})
    j.observe({"source_wait_resume": {"writer_progress": terminal()}})
    j.finish(0)
    assert stop(tmp_path) == {}


def test_validated_repair_still_requires_exact_resume_and_following_terminal(tmp_path):
    from xiaocao.kol.writer_progress import (
        ConvergenceLedger, FailureFingerprint, RepairValidationLedger, RepairValidationReceipt,
    )

    fingerprint = FailureFingerprint(
        adapter="xiaocao_wechat_live", category="identity_error", code="source_binding_failed",
        stage="recorded_catalog", failure_revision="a" * 40, provider_contract_version="capture_v1",
    )
    p = WriterProgress.repair_required(
        item_identity=IDENTITY, fingerprint=fingerprint, repair_revision=None,
        affected_set_digest="d" * 64, claim_receipt_summary=EMPTY,
        targeted_test_profile="kol_capture", narrow_resume_surface=f"xiaocao_wechat_live:{IDENTITY}",
        retryability="retryable",
    )
    j = journal(tmp_path)
    j.observe({"writer_progress": p.to_dict()})
    j.finish(2)
    ledger = ConvergenceLedger(tmp_path / "daily/convergence.jsonl")
    slot = "2026-12-09T11:00:00+08:00"
    ledger.record(p, slot=slot)
    assert stop(tmp_path)["decision"] == "block"
    validation = RepairValidationLedger(tmp_path / "validation.jsonl")
    receipt = validation.append(RepairValidationReceipt.create(
        message_id="c" * 64, content_sha256="d" * 64,
        failure_fingerprint=fingerprint.digest, failure_revision="a" * 40,
        failure_code=fingerprint.code, failure_stage=fingerprint.stage,
        repair_revision="b" * 40, target_branch="main", target_branch_revision="b" * 40,
        targeted_test_profile="kol_capture", test_command_digest="e" * 64,
        test_result_sha256="f" * 64, validated_at="2026-12-09T11:10:00+08:00",
    ))
    ledger.close_repair(fingerprint.digest, repair_receipt=receipt,
                        validation_ledger=validation, slot=slot)
    assert stop(tmp_path)["decision"] == "block"
    following = WriterProgress.from_dict(terminal())
    ledger.record_resume(fingerprint.digest, following=following, slot=slot, prior=p)
    assert stop(tmp_path)["decision"] == "block"  # Existing lifecycle is not the following result.
    resumed = journal(tmp_path, command="resume-source-repair")
    resumed.observe({"source_repair_resume": {"writer_progress": following.to_dict()}})
    resumed.finish(0)
    assert stop(tmp_path) == {}


def test_lock_busy_returns_bounded_block_and_does_not_hide_write_failure(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": wait()})
    j.finish(2)
    with j.path.with_suffix(".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = monotonic()
        assert stop(tmp_path)["decision"] == "block"
        assert monotonic() - started < 1.5


def test_journal_scope_and_integrity_are_verified(tmp_path):
    j = journal(tmp_path)
    j.finish(0)
    text = j.path.read_text().replace(AUTOMATION_ID, "other")
    j.path.write_text(text)
    assert stop(tmp_path)["decision"] == "block"
    j.path.write_text("[]\n")
    assert stop(tmp_path)["decision"] == "block"


def test_busy_or_resultless_success_cannot_consume_prior_exception(tmp_path):
    first = journal(tmp_path)
    first.finish(2, disposition="exception")
    busy = journal(tmp_path)
    busy.finish(0, disposition="source_busy")
    assert stop(tmp_path)["decision"] == "block"
    outside = journal(tmp_path)
    outside.finish(0)
    assert stop(tmp_path)["decision"] == "block"


def test_dead_original_process_is_closed_by_exact_receipted_recovery(tmp_path):
    j = journal(tmp_path)
    # A real no-longer-running PID, not a fake process completion flag.
    import subprocess
    process = subprocess.Popen(["/usr/bin/true"])
    process.wait()
    rows = j.rows()
    start = {k: v for k, v in rows[0].items() if k != "event_id"}
    start["pid"] = process.pid
    from xiaocao.kol._shared import append_integrity_jsonl
    j.path.unlink()
    append_integrity_jsonl(j.path, start, max_line_bytes=1024 * 1024,
                           label="test", error_factory=ValueError)
    assert stop(tmp_path)["decision"] == "block"
    recovered = journal(tmp_path, command="capture-xiaocao-handoff")
    recovered.observe({"identity": IDENTITY, "capture_job_id": CAPTURE,
                       "terminal_status": "completed", "handoff_dispatched": True})
    recovered.finish(0)
    capsule = write_handoff(tmp_path)
    write_readback(tmp_path, capsule)
    assert stop(tmp_path) == {}


@pytest.mark.parametrize("catalogue_returned", [True, False])
def test_crashed_primary_entry_keeps_unchecked_phases_and_accepts_owned_receipts(tmp_path, catalogue_returned):
    import subprocess
    from xiaocao.kol._shared import append_integrity_jsonl

    j = journal(tmp_path, command="capture-local", identity=None)
    process = subprocess.Popen(["/usr/bin/true"])
    process.wait()
    start = {k: v for k, v in j.rows()[0].items() if k != "event_id"}
    start["pid"] = process.pid
    j.path.unlink()
    append_integrity_jsonl(j.path, start, max_line_bytes=1024 * 1024,
                           label="test", error_factory=ValueError)
    j.observe({"waiting_items": [{"identity": IDENTITY, "capture_job_id": CAPTURE}]})
    j.phase_returned("source_sweep")
    if catalogue_returned:
        j.phase_returned("catalogue")
    resumed = journal(tmp_path, command="capture-xiaocao-handoff")
    resumed.observe({"identity": IDENTITY, "capture_job_id": CAPTURE,
                     "terminal_status": "completed", "already_completed": True})
    resumed.finish(0)
    write_readback(tmp_path, write_handoff(tmp_path))
    assert bool(stop(tmp_path)) == (not catalogue_returned)


def test_real_unready_capture_requires_complete_unbound_ledger(tmp_path):
    j = journal(tmp_path)
    j.observe({"writer_progress": wait(code="replay_check_not_due"),
               "waiting_items": [{"identity": IDENTITY, "capture_job_id": CAPTURE}]})
    j.finish(2)
    assert stop(tmp_path)["decision"] == "block"  # Missing ledger is not idle proof.
    path = tmp_path / "subscription/items" / IDENTITY / "capture_jobs.jsonl"
    path.parent.mkdir(parents=True)
    row = {"schema_version": 1, "job_id": CAPTURE, "status": "awaiting_capture", "event": "armed"}
    path.write_text(json.dumps(row) + "\n")
    assert stop(tmp_path) == {}
    path.write_text(json.dumps({**row, "recorded_parts": [{"download_task_id": "original"}]}) + "\n")
    assert stop(tmp_path)["decision"] == "block"


def test_cli_wrapper_keeps_repo_root_from_subdirectory(tmp_path, monkeypatch):
    from scripts import kol_daily

    roots = []
    original = kol_daily.CaptureCompletionJournal

    def isolated(root, session):
        roots.append(root)
        return original(tmp_path, session)

    child = tmp_path / "subdir"
    child.mkdir()
    monkeypatch.chdir(child)
    monkeypatch.setenv("CODEX_THREAD_ID", "session")
    monkeypatch.setenv("CODEX_AUTOMATION_ID", AUTOMATION_ID)
    monkeypatch.setattr(kol_daily, "CaptureCompletionJournal", isolated)
    monkeypatch.setattr("sys.argv", ["kol_daily.py", "capture-xiaocao-item"])

    def stub():
        kol_daily._completion_journal.start(args(tmp_path))
        kol_daily._print({"writer_progress": wait()})
        return 2

    monkeypatch.setattr(kol_daily, "_main", stub)
    assert kol_daily.main() == 2
    assert roots == [Path(kol_daily.__file__).resolve().parents[1]]
    assert stop(tmp_path)["decision"] == "block"


def test_cli_wrapper_respects_help_and_busy_exit(tmp_path, monkeypatch):
    from scripts import kol_daily
    from xiaocao.kol.daily import SourceExecutionBusy

    monkeypatch.setenv("CODEX_THREAD_ID", "session")
    monkeypatch.setenv("CODEX_AUTOMATION_ID", AUTOMATION_ID)
    original = kol_daily.CaptureCompletionJournal
    monkeypatch.setattr(kol_daily, "CaptureCompletionJournal", lambda root, session: original(tmp_path, session))
    monkeypatch.setattr("sys.argv", ["kol_daily.py", "capture-xiaocao-item", "--help"])
    with pytest.raises(SystemExit) as result:
        kol_daily.main()
    assert result.value.code == 0
    assert stop(tmp_path) == {}

    def busy():
        kol_daily._completion_journal.start(args(tmp_path))
        raise SourceExecutionBusy("xiaocao_wechat_live", "source_busy")

    monkeypatch.setattr(kol_daily, "_main", busy)
    with pytest.raises(SourceExecutionBusy):
        kol_daily.main()
    assert stop(tmp_path) == {}
