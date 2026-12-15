from __future__ import annotations

import json
from pathlib import Path

import pytest


def test_replay_module_has_no_live_output_default():
    from scripts.research_morning_snapshot_replay import DEFAULT_INBOX

    assert DEFAULT_INBOX == Path.home() / ".local/share/xiaocao-morning-inbox"
    assert "output/live" not in str(DEFAULT_INBOX)


def test_model_output_must_bind_both_real_inputs(tmp_path):
    from scripts.research_morning_snapshot_replay import _model_cases

    cases = []
    for name, snapshot in (("A", None), ("B", "c" * 64)):
        cases.append({"case": name, "authority": 0,
            "input_bindings": {"freeze_sha": "a" * 64, "request_sha": "b" * 64,
                               "snapshot_sha": snapshot},
            "candidate_order": ["1", "2"], "action": "keep_baseline",
            "formal_effect_proposal": {"eligible_codes": [], "wait": False,
                                       "skip_codes": [], "mode_overrides": []}})
    path = tmp_path / "model.json"
    from scripts.research_morning_snapshot_replay import _canonical_sha256
    delta = {"authority": 0}
    receipt = {"schema_version": "codex-shadow-model-readback.v1", "authority": 0,
        "actual_dispatch": "observed", "provider": "codex_remote",
        "thread_id": "thread", "turn_id": "turn", "model": "gpt-6.2-sol",
        "reasoning_effort": "xhigh", "readback": "independent_codex_remote_thread_turn",
        "result_object_sha256": _canonical_sha256({"cases": cases, "delta": delta})}
    receipt["receipt_sha256"] = _canonical_sha256(receipt)
    path.write_text(json.dumps({"execution_receipt": receipt, "cases": cases, "delta": delta}))
    a, b, _ = _model_cases(path, freeze_sha="a" * 64, request_sha="b" * 64,
                           snapshot_sha="c" * 64, frozen_codes=["1", "2"])
    assert a["input_bindings"]["snapshot_sha"] is None
    assert b["input_bindings"]["snapshot_sha"] == "c" * 64


def test_model_output_without_remote_readback_is_not_evaluated(tmp_path):
    from scripts.research_morning_snapshot_replay import _model_cases

    path = tmp_path / "model.json"
    path.write_text(json.dumps({"cases": [], "delta": {"authority": 0}}))
    with pytest.raises(ValueError, match="EXECUTION_RECEIPT_REQUIRED"):
        _model_cases(path, freeze_sha="a" * 64, request_sha="b" * 64,
                     snapshot_sha="c" * 64, frozen_codes=[])


def test_replay_output_must_stay_under_private_inbox(tmp_path):
    from scripts.research_morning_snapshot_replay import _private_output

    from scripts.research_morning_snapshot_replay import DEFAULT_INBOX
    allowed = DEFAULT_INBOX / "simulations/test-run"
    assert _private_output(allowed) == allowed.resolve()
    with pytest.raises(ValueError, match="PRIVATE_OUTPUT_ROOT_REQUIRED"):
        _private_output(tmp_path / "output/live/replay")


def test_no_orders_requires_all_explicit_terminal_containers_empty():
    from scripts.research_morning_snapshot_replay import _actual_execution

    run = {"status": "no_action", "reason": "NO_EXECUTABLE_STAR_E", "plan_count": 0,
           "final_plan": {"orders": [], "decisions": [{"order": None}]},
           "execution_receipts": [], "submission_observations": [], "order_wait": None,
           "persisted_plan_ids": [], "open_plan_reconciliations": []}
    assert _actual_execution(run)["orders_and_fills"] == "none_recorded"
    run["submission_observations"] = [{"status": "unknown"}]
    assert _actual_execution(run)["orders_and_fills"] == "unknown_or_present"
