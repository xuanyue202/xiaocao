from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("weekly_deep_review", ROOT / "scripts" / "weekly_deep_review.py")
wdr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wdr)


def _patch_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(wdr, "ROOT", tmp_path)
    monkeypatch.setattr(wdr, "ACTION_LOG", tmp_path / "reference" / "experience" / "distill_action_log.jsonl")
    monkeypatch.setattr(wdr, "CHANGE_LEDGER", tmp_path / "output" / "live" / "flywheel_change_ledger.jsonl")
    monkeypatch.setattr(wdr, "WEEKLY_DIR", tmp_path / "output" / "live")
    monkeypatch.setattr(wdr, "SCRATCH_DIR", tmp_path / ".scratch" / "weekly-deep-review")


def _fake_flywheel():
    return {
        "spinning": True,
        "strategy_flywheel": {"status": "blocked", "pending_pass_verdicts": ["XH-037"]},
        "knowledge": {
            "candidates_total": 39,
            "candidates_tested": 10,
            "candidates_retired": 5,
            "oldest_untested": "2026-06-01",
        },
        "warnings": [],
    }


def test_two_fridays_carry_strategy_findings_through_the_report_and_ledger(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    wdr.WEEKLY_DIR.mkdir(parents=True)
    wdr.CHANGE_LEDGER.write_text('{"date":"2026-11-27","mode":"PROPOSAL_ONLY"}\n')
    protocol = Path("docs/research/2026-11-30-mode-cash.json")
    (tmp_path/protocol).parent.mkdir(parents=True)
    (tmp_path/protocol).write_bytes((ROOT/protocol).read_bytes())
    registry = Path("reference/experience/research_protocols.yaml")
    (tmp_path/registry).parent.mkdir(parents=True)
    (tmp_path/registry).write_bytes((ROOT/registry).read_bytes())
    monkeypatch.setattr(wdr, '_git_status', lambda: [])
    # Exercise the weekly finalizer without requiring unrelated studies' owner decisions.
    monkeypatch.setattr(wdr.strategy_followup, 'weekly_state', lambda plan: None)
    monkeypatch.setattr(wdr.weekly_evidence, 'day_pair_follow_up', lambda plan: None)
    monkeypatch.setattr(wdr.eod_feedback, 'weekly_response_state', lambda plan: None)
    source = wdr.WEEKLY_DIR / 'decision_journal.jsonl'
    for friday in ('2026-12-04', '2026-12-11'):
        day = dt.date.fromisoformat(friday)
        source.write_text(json.dumps(dict(date=friday, reason='selection coverage gap')) + '\n')
        evidence = wdr.weekly_evidence.build_weekly_evidence(tmp_path, as_of=day, snapshot_dir=tmp_path/friday)
        inventory = evidence['strategy_insight_inventory']
        frozen = next(r for r in evidence['input_manifest']['files'] if r['path'].endswith('decision_journal.jsonl'))
        refs = [dict(path=frozen['path'], sha256=frozen['sha256'], locator='line:1')]
        answers = {}
        for key, old in inventory['open'].items():
            answers[key] = dict(thesis=old['thesis'], rival='候选覆盖改变了结果', falsifier='补齐名单后仍有差距',
                                milestone='下一份完整可成交候选单', owner='Paper 研究', reason='缺原始候选覆盖',
                                disposition='repair_evidence', next_review=(day+dt.timedelta(days=7)).isoformat(),
                                evidence=refs)
        new = []
        if friday == '2026-12-04':
            new.append('coverage-delay')
            answers['coverage-delay'] = dict(answers['mode-cash'], thesis='候选采集过迟使可成交标的减少',
                                             disposition='propose_protocol_review', protocol_work='核对到达时刻与可成交报价')
        else:
            assert inventory['open']['coverage-delay']['first_seen'] == '2026-12-04'
        plan = dict(date=friday, data_evidence_review=evidence,
                    strategy_insight_responses=dict(input_manifest_sha256=evidence['input_manifest']['sha256'],
                    discovery=dict(reason='检查候选遗漏对收益的影响', new_ids=new, evidence=refs), items=answers))
        path = tmp_path / 'plan.json'
        path.write_text(json.dumps(plan))
        result = wdr.finalize_plan(plan_path=path, mode=wdr.MODE_PROPOSAL, validation=[], allow_commit=False)
        assert '候选采集过迟' in (tmp_path/result['report']).read_text()
        state = json.loads(wdr.CHANGE_LEDGER.read_text().splitlines()[-1])['strategy_insights']
        assert state['items']['coverage-delay']['first_seen'] == '2026-12-04'
        ticket = state['items']['coverage-delay']['work_items']['propose_protocol_review']
        assert '2026-12-04' in ticket and '核对到达时刻' in (tmp_path/ticket).read_text()
        assert result['issues'] == ([ticket] if new else [])


@pytest.mark.parametrize("sidecar", [".wait.json", ".orders.json"])
def test_execution_watch_separates_wait_contract_from_terminal_receipt(tmp_path, sidecar):
    archive = tmp_path / "output/live/book_b_live_execution/runs/intraday/archive"
    archive.mkdir(parents=True)
    stem = "2026-10-23-closing-example"
    (archive / (stem + sidecar)).write_text(json.dumps({
        "run_id": stem, "mode": "claimed_orders_readback_only", "budget_seconds": 120,
        "started_at": "2026-10-23T14:45:00+08:00",
        "deadline": "2026-10-23T14:47:00+08:00",
    }))
    receipt = archive / (stem + ".json")
    receipt.write_text(json.dumps({"trade_date": "2026-10-23", "phase": "closing",
                                    "status": "blocked", "reason": "UNRESOLVED_ORDER"}))
    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 23))
    assert watch["checkpoint_count"] == 1
    assert watch["blocked_checkpoints"][0]["reason"] == "UNRESOLVED_ORDER"
    assert watch["missing_eod_dates"] == ["2026-10-23"]
    receipt.unlink()
    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 23))
    assert watch["checkpoint_count"] == 0
    assert watch["status"] == "review_required"
    assert watch["blocked_checkpoints"][0]["reason"] == "CHECKPOINT_TERMINAL_RECEIPT_MISSING"
    receipt.write_text(json.dumps({"trade_date": "2026-10-22", "phase": "closing"}))
    with pytest.raises(ValueError, match="WEEKLY_EXECUTION_CHECKPOINT_INVALID"):
        wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 23))


@pytest.mark.parametrize("pre_staged_runtime", [False, True])
def test_finalize_commits_exact_ignored_weekly_artifacts(tmp_path, monkeypatch, pre_staged_runtime):
    _patch_paths(monkeypatch, tmp_path)
    for args in [("init",), ("config", "user.name", "Weekly Test"),
                 ("config", "user.email", "weekly@example.invalid"),
                 ("config", "commit.gpgsign", "false")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text("output/\n", encoding="utf-8")
    runtime = tmp_path / "output/live/private_account.json"
    runtime.parent.mkdir(parents=True)
    runtime.write_text('{"private":"excluded"}', encoding="utf-8")
    if pre_staged_runtime:
        subprocess.run(["git", "add", "-f", "--", "output/live/private_account.json"],
                       cwd=tmp_path, check=True, capture_output=True)
    draft = tmp_path / "docs/unrelated/draft.md"
    draft.parent.mkdir(parents=True)
    draft.write_text("original WIP", encoding="utf-8")
    proposal = wdr._proposal(
        pid="point-in-time-evidence", title="Evidence design", reason="Missing paired data",
        source="reference/experience/distill_action_log.jsonl", recommended_action="Collect evidence",
        evidence=wdr._evidence_bundle(problem="Missing data", attribution="Fixed inventory",
                                     artifact="snapshot.json", baseline="Not run", overfit="OOS required",
                                     scope="Research design"),
    )
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({
        "date": "2026-10-02", "proposals": [proposal],
        "pre_existing_dirty": ["?? docs/unrelated/"]
        + (["A  output/live/private_account.json"] if pre_staged_runtime else []),
    }), encoding="utf-8")
    result = wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_PROPOSAL,
                               validation=["focused verification: PASS"], allow_commit=True)
    tracked = subprocess.run(["git", "ls-tree", "-r", "--name-only", "HEAD"], cwd=tmp_path, check=True,
                             capture_output=True, text=True).stdout.splitlines()
    assert result["commit"]
    assert tracked == [".scratch/weekly-deep-review/2026-10-02/point-in-time-evidence.md",
                       "output/live/flywheel_change_ledger.jsonl",
                       "output/live/weekly_review_2026-10-02.md"]
    ledger = json.loads(wdr.CHANGE_LEDGER.read_text(encoding="utf-8"))
    assert ledger["files_changed"] == tracked
    assert draft.read_text(encoding="utf-8") == "original WIP"
    assert runtime.read_text(encoding="utf-8") == '{"private":"excluded"}'
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=tmp_path, check=True,
                            capture_output=True, text=True).stdout.splitlines()
    assert staged == (["output/live/private_account.json"] if pre_staged_runtime else [])


def test_execution_repair_watch_carries_blocked_eod_into_weekly_plan(tmp_path):
    archive = tmp_path / "output/live/book_b_live_execution/runs/intraday/archive"
    archive.mkdir(parents=True)
    (archive / "2026-09-18-eod-example.json").write_text(json.dumps({
        "trade_date": "2026-09-18", "phase": "eod", "status": "blocked",
        "reason": "LIVE_BOOK_B_OPEN_EXECUTION_RECONCILE_REQUIRED",
    }), encoding="utf-8")
    review = tmp_path / "output/live/daily_execution_review_2026-09-18.md"
    review.write_text("SELL 6007019 zero fill; next morning impact unreviewed\n", encoding="utf-8")

    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 9, 18))

    assert watch["status"] == "review_required"
    assert watch["missing_settlement_dates"] == ["2026-09-18"]
    assert watch["blocked_checkpoints"][0]["reason"] == "LIVE_BOOK_B_OPEN_EXECUTION_RECONCILE_REQUIRED"
    assert watch["daily_reviews"][0]["evidence"]["sha256"]
    assert "不能只归为外部状态" in "\n".join(wdr._render_execution_repair_watch({"execution_repair_watch": watch}))
    assert not wdr._source_is_fixed("output/live/book_b_live_execution/events.jsonl")


def test_execution_repair_watch_uses_as_of_order_state(tmp_path, monkeypatch):
    events = tmp_path / "output/live/book_b_live_execution/events.jsonl"
    events.parent.mkdir(parents=True)
    rows = [
        {"plan_id": "book-b:2026-09-18:000572.XSHE:SELL:x", "ts": "2026-09-18T15:16:00+08:00",
         "state": "acknowledged", "sequence": 1,
         "receipt": {"reason": "zero_fill", "broker_order_id": "6007019", "filled_shares": 0}},
        {"plan_id": "book-b:2026-09-18:000572.XSHE:SELL:x", "ts": "2026-09-21T09:30:00+08:00",
         "state": "filled", "sequence": 2, "receipt": {"filled_shares": 1800}},
    ]
    events.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    monkeypatch.setattr(wdr, "open_execution_plan_ids", lambda _: ())

    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 9, 18))

    assert [(row["state"], row["event_sequence"]) for row in watch["open_plans"]] == [("acknowledged", 1)]


def test_execution_watch_exempts_only_calendar_proved_holidays(tmp_path):
    archive = tmp_path / "output/live/book_b_live_execution/runs/intraday/archive"
    archive.mkdir(parents=True)
    for day, latest, query in [
        ("2026-10-01", "2026-09-30", "2026-10-01"),
        ("2026-10-02", "2026-10-02", "2026-10-02"),
        ("2026-09-30", "2026-09-29", "2026-09-29"),
    ]:
        (archive / f"{day}-eod-example.json").write_text(json.dumps({
            "trade_date": day, "phase": "eod", "status": "no_action",
            "reason": "NON_TRADING_DAY", "calendar": {
                "query_date": query, "latest_trading_date": latest,
                "source": "xiaocao:/stock/trade_cal",
            },
        }), encoding="utf-8")
    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 2))
    assert watch["non_trading_dates"] == ["2026-10-01"]
    assert watch["missing_settlement_dates"] == ["2026-09-30", "2026-10-02"]


def test_execution_watch_conflicting_eod_does_not_hide_settlement_gap(tmp_path):
    archive = tmp_path / "output/live/book_b_live_execution/runs/intraday/archive"
    archive.mkdir(parents=True)
    for suffix, payload in [
        ("skip", {"status": "no_action", "reason": "NON_TRADING_DAY", "calendar": {
            "query_date": "2026-10-02", "latest_trading_date": "2026-09-30",
            "source": "xiaocao:/stock/trade_cal"}}),
        ("blocked", {"status": "blocked", "reason": "OPEN_ORDER"}),
    ]:
        (archive / f"2026-10-02-eod-{suffix}.json").write_text(json.dumps({
            "trade_date": "2026-10-02", "phase": "eod", **payload,
        }), encoding="utf-8")
    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 2))
    assert watch["non_trading_dates"] == []
    assert watch["missing_settlement_dates"] == ["2026-10-02"]


def test_holiday_closing_does_not_substitute_for_missing_eod(tmp_path):
    archive = tmp_path / "output/live/book_b_live_execution/runs/intraday/archive"
    archive.mkdir(parents=True)
    (archive / "2026-10-02-closing-skip.json").write_text(json.dumps({
        "trade_date": "2026-10-02", "phase": "closing", "status": "no_action",
        "reason": "NON_TRADING_DAY", "calendar": {
            "query_date": "2026-10-02", "latest_trading_date": "2026-09-30",
            "source": "xiaocao:/stock/trade_cal",
        },
    }), encoding="utf-8")
    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 2))
    assert watch["missing_eod_dates"] == ["2026-10-02"]
    assert watch["non_trading_dates"] == []


def test_missing_eod_does_not_hide_missing_daily_review(tmp_path):
    archive = tmp_path / "output/live/book_b_live_execution/runs/intraday/archive"
    archive.mkdir(parents=True)
    for day in ("2026-10-12", "2026-10-14"):
        (archive / f"{day}-closing-example.json").write_text(json.dumps({
            "trade_date": day, "phase": "closing", "status": "observed",
            "reason": "NO_NEW_LIVE_SELL_HANDOFF",
        }), encoding="utf-8")
    review = tmp_path / "output/live/daily_execution_review_2026-10-14.md"
    review.write_text("Original closing reviewed; EOD remains missing.\n", encoding="utf-8")

    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 16))

    assert watch["missing_eod_dates"] == ["2026-10-12", "2026-10-14"]
    assert watch["missing_daily_review_dates"] == ["2026-10-12"]
    assert [row["date"] for row in watch["daily_reviews"]] == ["2026-10-14"]
    assert watch["status"] == "review_required"


def test_holiday_eod_preserves_earlier_closing_failure_without_settlement_duty(tmp_path):
    archive = tmp_path / "output/live/book_b_live_execution/runs/intraday/archive"
    archive.mkdir(parents=True)
    (archive / "2026-10-01-closing-failed.json").write_text(json.dumps({
        "trade_date": "2026-10-01", "phase": "closing", "status": "blocked",
        "reason": "SUMMARY_UNPROVEN",
    }), encoding="utf-8")
    (archive / "2026-10-01-eod-skip.json").write_text(json.dumps({
        "trade_date": "2026-10-01", "phase": "eod", "status": "no_action",
        "reason": "NON_TRADING_DAY", "calendar": {
            "query_date": "2026-10-01", "latest_trading_date": "2026-09-30",
            "source": "xiaocao:/stock/trade_cal",
        },
    }), encoding="utf-8")
    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 2))
    assert watch["non_trading_dates"] == ["2026-10-01"]
    assert watch["missing_settlement_dates"] == []
    assert watch["blocked_checkpoints"][0]["reason"] == "SUMMARY_UNPROVEN"


def test_execution_watch_preserves_but_rejects_original_unresolved_settlement(tmp_path):
    state = tmp_path / "output/live/book_b_live_execution"
    archive = state / "runs/intraday/archive"
    archive.mkdir(parents=True)
    (state / "settlements").mkdir()
    settlement = {"trade_date": "2026-09-28", "status": "settled"}
    settlement["settlement_sha256"] = wdr.canonical_sha256(settlement)
    path = state / "settlements/2026-09-28.json"
    original = json.dumps(settlement).encode()
    path.write_bytes(original)
    (archive / "2026-09-28-eod-example.json").write_text(json.dumps({
        "trade_date": "2026-09-28", "phase": "eod", "status": "executed",
        "settlement": settlement, "reconciliation_receipts": [
            {"plan_id": "old-sell", "state": "unknown"}],
    }), encoding="utf-8")
    watch = wdr.build_execution_repair_watch(tmp_path, as_of=dt.date(2026, 10, 2))
    assert watch["missing_settlement_dates"] == ["2026-09-28"]
    assert watch["rejected_settlements"][0]["plan_ids"] == ["old-sell"]
    assert path.read_bytes() == original


def _write_protocol_registry(root: Path):
    path = root / "reference" / "experience" / "research_protocols.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        """
schema_version: 1
protocols:
  - id: shortline-book-b-v1
    name: Shortline test protocol
    scope: Test strategy changes
    strategy_kernel: []
    allowed_change_surfaces: []
    forbidden_change_surfaces: []
    sample_policy: {}
    required_manifest_fields:
      - schema_version
      - protocol_id
      - hypothesis_id
      - inputs.trades_sha256
      - artifacts.trades
      - artifacts.verdict
      - verdict.status
      - git.commit
      - git.dirty
    required_artifacts:
      - manifest.json
      - trades.jsonl
      - verdict.json
    promotion_boundary: {}
    rollback: git revert <commit>
""".strip() + "\n",
        encoding="utf-8",
    )
    return path


def _write_research_manifest(root: Path, *, write_artifacts: bool = True):
    path = root / "output" / "research" / "runs" / "demo" / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    verdict_path = path.parent / "verdict.json"
    trades_path = path.parent / "trades.jsonl"
    path.write_text(json.dumps({
        "schema_version": 1,
        "protocol_id": "shortline-book-b-v1",
        "hypothesis_id": "XH-037",
        "inputs": {"trades_sha256": "a" * 64},
        "artifacts": {"trades": str(trades_path), "verdict": str(verdict_path)},
        "verdict": {"status": "PASS"},
        "diagnostics": {"coverage": {"pick_alpha": 10}},
        "git": {"commit": "abc123", "dirty": True},
    }, ensure_ascii=False), encoding="utf-8")
    if write_artifacts:
        trades_path.write_text('{"day":"2026-07-01","strat_ret":0.02,"base_ret":0.01}\n', encoding="utf-8")
        verdict_path.write_text('{"verdict":"PASS"}\n', encoding="utf-8")
    return path


def test_build_plan_routes_pass_pending_and_instrumentation_todo(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    wdr.ACTION_LOG.parent.mkdir(parents=True)
    wdr.ACTION_LOG.write_text(json.dumps({
        "date": "2026-07-02",
        "kind": "盘后复盘",
        "file": "2026-07-02_review.json",
        "routing": ["instrumentation"],
        "instrumentation_todo": "record first alert +1m path",
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setattr(wdr.flywheel, "check_flywheel", lambda **_: _fake_flywheel())
    monkeypatch.setattr(wdr, "_load_sweep_json", lambda: {"scoreboard": {}, "pass_evidence": ["XH-037"], "queue": []})
    monkeypatch.setattr(wdr, "_git_status", lambda: [" M docs/existing.md"])

    plan = wdr.build_plan(as_of=dt.date(2026, 7, 2), output=tmp_path / "plan.json")

    assert plan["mode_recommendation"] == wdr.MODE_PROPOSAL
    ids = {p["id"] for p in plan["proposals"]}
    assert "pass-pending-xh-037" in ids
    auto_ids = {c["id"] for c in plan["auto_apply_candidates"]}
    assert any(i.startswith("instrumentation-2026-07-02") for i in auto_ids)
    assert plan["rules"]["outside_fixed_inputs"] == "proposal_only_requires_user_confirmation"
    assert plan["rules"]["instrumentation_todo"].startswith("auto_apply")


def test_build_plan_keeps_non_ascii_instrumentation_ids_unique(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    wdr.ACTION_LOG.parent.mkdir(parents=True)
    rows = [
        {
            "date": "2026-08-06",
            "kind": "公开直播复盘",
            "file": "2026-08-06_lv_xiaotong_review.json",
            "routing": ["instrumentation"],
            "instrumentation_todo": "跟踪人工智能和存储预期差。",
        },
        {
            "date": "2026-08-06",
            "kind": "盘前大师班",
            "file": "2026-08-06_xiaocao_morning.json",
            "routing": ["instrumentation"],
            "instrumentation_todo": "记录首次资格时间与位置层级。",
        },
    ]
    wdr.ACTION_LOG.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    done_fw = _fake_flywheel()
    done_fw["strategy_flywheel"] = {
        "status": "open",
        "pending_pass_verdicts": [],
    }
    monkeypatch.setattr(wdr.flywheel, "check_flywheel", lambda **_: done_fw)
    monkeypatch.setattr(
        wdr,
        "_load_sweep_json",
        lambda: {"scoreboard": {}, "pass_evidence": [], "queue": []},
    )
    monkeypatch.setattr(wdr, "_git_status", lambda: [])

    plan = wdr.build_plan(
        as_of=dt.date(2026, 8, 7),
        output=tmp_path / "plan.json",
    )

    ids = [row["id"] for row in plan["auto_apply_candidates"]]
    assert len(ids) == 2
    assert len(set(ids)) == 2
    assert all(identity.startswith("instrumentation-2026-08-06-") for identity in ids)


def test_finalize_rejects_duplicate_candidate_ids(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    plan = {
        "date": "2026-08-07",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [],
        "flywheel": _fake_flywheel(),
        "sweep": {"scoreboard": {}, "pass_evidence": []},
        "recent_action_summary": [],
        "auto_apply_candidates": [
            {"id": "duplicate-id"},
            {"id": "duplicate-id"},
        ],
        "proposals": [],
        "mode_recommendation": wdr.MODE_AUTO,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    try:
        wdr.finalize_plan(
            plan_path=plan_path,
            mode=wdr.MODE_AUTO,
            validation=["pytest: PASS"],
            allow_commit=False,
        )
    except SystemExit as exc:
        assert "candidate ids must be unique" in str(exc)
    else:
        raise AssertionError("duplicate candidate ids should fail closed")


def test_build_plan_skips_resolved_instrumentation_todo(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    wdr.ACTION_LOG.parent.mkdir(parents=True)
    wdr.ACTION_LOG.write_text(json.dumps({
        "date": "2026-07-02",
        "kind": "盘后复盘",
        "file": "2026-07-02_review.json",
        "routing": ["instrumentation"],
        "instrumentation_todo": "implemented: scripts/strategy_hit_audit.py",
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    done_fw = _fake_flywheel()
    done_fw["strategy_flywheel"] = {"status": "open", "pending_pass_verdicts": []}
    monkeypatch.setattr(wdr.flywheel, "check_flywheel", lambda **_: done_fw)
    monkeypatch.setattr(wdr, "_load_sweep_json", lambda: {"scoreboard": {}, "pass_evidence": [], "queue": []})
    monkeypatch.setattr(wdr, "_git_status", lambda: [])

    plan = wdr.build_plan(as_of=dt.date(2026, 7, 2), output=tmp_path / "plan.json")

    assert plan["mode_recommendation"] == wdr.MODE_NONE
    assert plan["proposals"] == []
    assert plan["auto_apply_candidates"] == []


def test_finalize_writes_report_ledger_and_proposal_issue(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(wdr, "_stage_and_commit", lambda **_: None)
    plan = {
        "date": "2026-07-02",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [],
        "flywheel": _fake_flywheel(),
        "sweep": {"scoreboard": {}, "pass_evidence": ["XH-037"]},
        "recent_action_summary": [{
            "date": "2026-07-01",
            "kind": "盘后复盘",
            "file": "2026-07-01_review.json",
            "posture_update": "确认趋势主线尾声高低切，修复偏减仓。",
            "playbook_update": "高低切要按阶段区分。",
            "hypothesis_update": "新增大涨次日不接 vs 回调低吸候选。",
            "audit_evidence": "信濠光电是真正重合样本。",
            "instrumentation_todo": "补命中审计投影工具。",
        }],
        "auto_apply_candidates": [],
        "proposals": [{
            "id": "pass-pending-xh-037",
            "title": "PASS verdict pending strategy consumption",
            "source": "scripts/flywheel_selfcheck.py",
            "reason": "PASS pending",
            "requires_confirmation": True,
            "recommended_action": "confirm mapping",
            "evidence_bundle": wdr._evidence_bundle(
                problem="PASS pending",
                attribution="ledger says PASS",
                artifact="kronos_screen/HYPOTHESES.jsonl",
                baseline="unapplied",
                overfit="already guarded",
                scope="paper strategy",
            ),
        }],
        "mode_recommendation": wdr.MODE_PROPOSAL,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    result = wdr.finalize_plan(plan_path=plan_path, mode=None,
                               validation=["bash -n scripts/auto_daily.sh: PASS"],
                               allow_commit=False)

    report = tmp_path / result["report"]
    ledger = tmp_path / result["ledger"]
    text = report.read_text(encoding="utf-8")
    assert report.exists() and "PROPOSAL_ONLY" in text
    assert "## 需要你看/确认的事项" in text
    assert "## 这批转录给我的启发" in text
    assert "确认趋势主线尾声高低切" in text
    assert "信濠光电是真正重合样本" in text
    assert "## 已经改进/沉淀到哪里" in text
    assert "Human Attention" not in text
    assert "NEEDS_CONFIRMATION" not in text
    assert result["issues"] == [".scratch/weekly-deep-review/2026-07-02/pass-pending-xh-037.md"]
    assert (tmp_path / result["issues"][0]).exists()
    rows = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert rows[-1]["mode"] == wdr.MODE_PROPOSAL
    assert rows[-1]["weekly_report"] == "output/live/weekly_review_2026-07-02.md"


def test_finalize_ledger_excludes_pre_existing_dirty_allowed_files(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(wdr, "_stage_and_commit", lambda **_: None)
    monkeypatch.setattr(wdr, "_git_status", lambda: [
        " M scripts/pre_existing_dirty.py",
        "?? output/live/weekly_review_2026-07-02.md",
        "?? output/live/flywheel_change_ledger.jsonl",
    ])
    plan = {
        "date": "2026-07-02",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [" M scripts/pre_existing_dirty.py"],
        "flywheel": _fake_flywheel(),
        "sweep": {},
        "auto_apply_candidates": [],
        "proposals": [],
        "mode_recommendation": wdr.MODE_NONE,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    result = wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_PROPOSAL,
                               validation=[], allow_commit=False)

    rows = [json.loads(l) for l in (tmp_path / result["ledger"]).read_text(encoding="utf-8").splitlines()]
    assert "scripts/pre_existing_dirty.py" not in rows[-1]["files_changed"]
    assert rows[-1]["files_changed"] == [
        "output/live/flywheel_change_ledger.jsonl",
        "output/live/weekly_review_2026-07-02.md",
    ]
    report = (tmp_path / result["report"]).read_text(encoding="utf-8")
    assert "本地工作区提醒，不是策略判断" in report
    assert "scripts/pre_existing_dirty.py" in report
    assert "BLOCKED_BY_DIRTY_FILE" not in report


def test_no_commit_skips_staging(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(wdr, "_git_status", lambda: ["?? output/live/weekly_review_2026-07-02.md"])

    def fake_run(cmd, *, check=False):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(wdr, "_run", fake_run)
    report = tmp_path / "output" / "live" / "weekly_review_2026-07-02.md"
    report.parent.mkdir(parents=True)
    report.write_text("report", encoding="utf-8")

    sha = wdr._stage_and_commit(
        plan={"date": "2026-07-02", "pre_existing_dirty": []},
        mode=wdr.MODE_PROPOSAL,
        validation=[],
        report_path=report,
        created_issues=[],
        allow_commit=False,
    )

    assert sha is None
    assert not any(cmd[:2] == ["git", "add"] for cmd in calls)
    assert not any(cmd[:2] == ["git", "commit"] for cmd in calls)


def test_allowed_commit_paths_are_narrow():
    assert wdr._allowed_path("scripts/weekly_deep_review.py", date_s="2026-07-02")
    assert wdr._allowed_path("output/live/weekly_review_2026-07-02.md", date_s="2026-07-02")
    assert wdr._allowed_path("output/live/flywheel_change_ledger.jsonl", date_s="2026-07-02")
    assert not wdr._allowed_path("output/live/paper_account.json", date_s="2026-07-02")
    assert not wdr._allowed_path("output/.cache/xiaocao.db", date_s="2026-07-02")


def test_weekly_report_does_not_select_extra_input_experiments(tmp_path):
    data = wdr.weekly_evidence.build_weekly_evidence(tmp_path, as_of=dt.date(2026, 10, 16))
    original_ids = [row["experiment_id"] for row in data["exploration_proposals"]]
    slot = {"id": "stable", "experiment_id": "stable-experiment", "objective": "selected-objective",
            "falsifier": "selected-falsifier", "required_evidence": ["paired-inputs"],
            "owner": "weekly", "rollback": "retain-baseline", "next_review": "2026-10-23"}
    report = wdr._render_report(
        {"date": "2026-10-16", "data_evidence_review": data,
         "kol_system_review": {"experiment_slots": [slot]}},
        mode=wdr.MODE_PROPOSAL, validation=[], created_issues=[], staged_files=[], blocked_dirty=[],
    )

    assert slot["objective"] in report
    narrative = report.partition("```json")[0]
    assert original_ids and all(identifier not in narrative for identifier in original_ids)
    assert all(identifier in report for identifier in original_ids)  # Original audit inputs remain available.
    assert [row["experiment_id"] for row in data["exploration_proposals"]] == original_ids
    standalone = "\n".join(wdr.weekly_evidence.render_weekly_evidence(data))
    assert all(identifier in standalone for identifier in original_ids)


def test_auto_applied_finalize_requires_candidate_and_validation(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    plan = {
        "date": "2026-07-02",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [],
        "flywheel": _fake_flywheel(),
        "sweep": {},
        "auto_apply_candidates": [],
        "proposals": [],
        "mode_recommendation": wdr.MODE_NONE,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    try:
        wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_AUTO,
                          validation=["pytest: PASS"], allow_commit=False)
    except SystemExit as e:
        assert "auto_apply_candidates" in str(e)
    else:
        raise AssertionError("AUTO_APPLIED without auto_apply_candidates should fail")

    plan["auto_apply_candidates"] = [{"id": "x", "evidence_bundle": {}}]
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    try:
        wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_AUTO,
                          validation=[], allow_commit=False)
    except SystemExit as e:
        assert "validation" in str(e)
    else:
        raise AssertionError("AUTO_APPLIED without validation should fail")

    try:
        wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_AUTO,
                          validation=["pytest: PASS"], allow_commit=False)
    except SystemExit as e:
        assert "candidate validation failed" in str(e)
    else:
        raise AssertionError("AUTO_APPLIED with incomplete evidence should fail")


def test_strategy_auto_applied_requires_protocol_and_manifest(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    plan = {
        "date": "2026-07-02",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [],
        "flywheel": _fake_flywheel(),
        "sweep": {},
        "auto_apply_candidates": [{
            "id": "auto-qibao-rule",
            "title": "Apply qibao paper-only rule",
            "source": "kronos_screen/HYPOTHESES.jsonl",
            "recommended_change": "Enable paper-only emitted mode backed by XH-037 PASS.",
            "evidence_bundle": wdr._evidence_bundle(
                problem="XH-037 PASS remains unapplied",
                attribution="Verdict ledger contains PASS and fixed-input weekly plan selected it.",
                artifact="kronos_screen/HYPOTHESES.jsonl",
                baseline="Current strategy does not consume the passed qibao evidence.",
                overfit="research_run PASS with multiple-comparison correction.",
                scope="paper/simulation strategy code",
            ),
        }],
        "proposals": [],
        "mode_recommendation": wdr.MODE_AUTO,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    try:
        wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_AUTO,
                          validation=["pytest: PASS"], allow_commit=False)
    except SystemExit as e:
        text = str(e)
        assert "protocol_id" in text
        assert "research_manifest" in text
    else:
        raise AssertionError("strategy AUTO_APPLIED without protocol/manifest should fail")


def test_auto_applied_can_merge_candidate_file_and_finalize_without_commit(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    _write_protocol_registry(tmp_path)
    manifest = _write_research_manifest(tmp_path)
    monkeypatch.setattr(wdr, "_stage_and_commit", lambda **_: None)
    monkeypatch.setattr(wdr, "_git_status", lambda: [
        "?? output/live/weekly_review_2026-07-02.md",
        "?? output/live/flywheel_change_ledger.jsonl",
    ])
    plan = {
        "date": "2026-07-02",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [],
        "flywheel": _fake_flywheel(),
        "sweep": {},
        "auto_apply_candidates": [],
        "proposals": [],
        "mode_recommendation": wdr.MODE_NONE,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    candidate = {
        "id": "auto-qibao-rule",
        "title": "Apply qibao paper-only rule",
        "source": "kronos_screen/HYPOTHESES.jsonl",
        "change_type": "paper_strategy",
        "protocol_id": "shortline-book-b-v1",
        "research_manifest": str(manifest.relative_to(tmp_path)),
        "recommended_change": "Enable paper-only emitted mode backed by XH-037 PASS.",
        "evidence_bundle": wdr._evidence_bundle(
            problem="XH-037 PASS remains unapplied",
            attribution="Verdict ledger contains PASS and fixed-input weekly plan selected it.",
            artifact="kronos_screen/HYPOTHESES.jsonl",
            baseline="Current strategy does not consume the passed qibao evidence.",
            overfit="research_run PASS with multiple-comparison correction; this test only validates the harness path.",
            scope="paper/simulation strategy code",
        ),
    }
    cand_path = tmp_path / "candidate.json"
    cand_path.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")

    result = wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_AUTO,
                               auto_apply_candidate_paths=[cand_path],
                               validation=["pytest: PASS"],
                               allow_commit=False)

    report = (tmp_path / result["report"]).read_text(encoding="utf-8")
    assert "AUTO_APPLIED" in report
    assert "auto-qibao-rule" in report
    rows = [json.loads(l) for l in (tmp_path / result["ledger"]).read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["mode"] == wdr.MODE_AUTO
    assert rows[-1]["evidence_bundle"][0]["problem_observed"] == "XH-037 PASS remains unapplied"


def test_strategy_auto_applied_requires_manifest_artifact_files(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    _write_protocol_registry(tmp_path)
    manifest = _write_research_manifest(tmp_path, write_artifacts=False)
    plan = {
        "date": "2026-07-02",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [],
        "flywheel": _fake_flywheel(),
        "sweep": {},
        "auto_apply_candidates": [{
            "id": "auto-qibao-rule",
            "title": "Apply qibao paper-only rule",
            "source": "kronos_screen/HYPOTHESES.jsonl",
            "change_type": "paper_strategy",
            "protocol_id": "shortline-book-b-v1",
            "research_manifest": str(manifest.relative_to(tmp_path)),
            "recommended_change": "Enable paper-only emitted mode backed by XH-037 PASS.",
            "evidence_bundle": wdr._evidence_bundle(
                problem="XH-037 PASS remains unapplied",
                attribution="Verdict ledger contains PASS and fixed-input weekly plan selected it.",
                artifact="kronos_screen/HYPOTHESES.jsonl",
                baseline="Current strategy does not consume the passed qibao evidence.",
                overfit="research_run PASS with multiple-comparison correction.",
                scope="paper/simulation strategy code",
            ),
        }],
        "proposals": [],
        "mode_recommendation": wdr.MODE_AUTO,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    try:
        wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_AUTO,
                          validation=["pytest: PASS"], allow_commit=False)
    except SystemExit as e:
        text = str(e)
        assert "missing required artifact" in text
        assert "trades.jsonl" in text
        assert "verdict.json" in text
    else:
        raise AssertionError("strategy AUTO_APPLIED with missing research artifacts should fail")


def test_strategy_auto_applied_rejects_non_passing_manifest(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    _write_protocol_registry(tmp_path)
    manifest = _write_research_manifest(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["verdict"]["status"] = "REJECTED"
    manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    candidate = {
        "id": "rejected-strategy",
        "title": "Do not promote rejected strategy evidence",
        "source": "kronos_screen/HYPOTHESES.jsonl",
        "change_type": "paper_strategy",
        "protocol_id": "shortline-book-b-v1",
        "research_manifest": str(manifest.relative_to(tmp_path)),
        "recommended_change": "This must remain blocked.",
        "evidence_bundle": wdr._evidence_bundle(
            problem="Strategy evidence is rejected.",
            attribution="Protocol-bound manifest says REJECTED.",
            artifact=str(manifest.relative_to(tmp_path)),
            baseline="No paper strategy promotion.",
            overfit="The corrected executable guard did not pass significance.",
            scope="paper/simulation strategy code",
        ),
    }

    errors = wdr._research_protocol_errors(candidate)

    assert any("verdict must be PASS" in error and "REJECTED" in error for error in errors)


def test_report_quality_research_output_does_not_require_protocol_manifest(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(wdr, "_stage_and_commit", lambda **_: None)
    monkeypatch.setattr(wdr, "_git_status", lambda: [
        "?? output/live/weekly_review_2026-07-02.md",
        "?? output/live/flywheel_change_ledger.jsonl",
    ])
    plan = {
        "date": "2026-07-02",
        "fixed_inputs": wdr.FIXED_INPUTS,
        "pre_existing_dirty": [],
        "flywheel": _fake_flywheel(),
        "sweep": {},
        "auto_apply_candidates": [{
            "id": "paper-vs-market-format",
            "title": "Improve paper-vs-market report readability",
            "source": "output/research/paper_vs_market_2026-06-01_2026-07-02.md",
            "change_type": "report_quality",
            "recommended_change": "Add a compact index comparison line to the weekly report.",
            "evidence_bundle": wdr._evidence_bundle(
                problem="Weekly report needs a clearer passive-index comparison.",
                attribution="Fixed paper-vs-market report exposes the missing comparison line.",
                artifact="output/research/paper_vs_market_2026-06-01_2026-07-02.md",
                baseline="Readers must inspect the research report manually.",
                overfit="Read-only report formatting; no strategy parameter or fill behavior changes.",
                scope="report-quality only",
            ),
        }],
        "proposals": [],
        "mode_recommendation": wdr.MODE_AUTO,
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    result = wdr.finalize_plan(plan_path=plan_path, mode=wdr.MODE_AUTO,
                               validation=["pytest: PASS"], allow_commit=False)

    assert result["mode"] == wdr.MODE_AUTO
    rows = [json.loads(l) for l in (tmp_path / result["ledger"]).read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["evidence_bundle"][0]["problem_observed"] == "Weekly report needs a clearer passive-index comparison."


def test_plan_integrates_frozen_data_review_and_final_report(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(wdr.flywheel, 'check_flywheel', lambda **_: _fake_flywheel())
    monkeypatch.setattr(wdr, '_load_sweep_json', lambda: {})
    monkeypatch.setattr(wdr, '_git_status', lambda: [])
    plan = wdr.build_plan(as_of=dt.date(2026, 9, 18), output=tmp_path / 'audit/plan.json')
    assert plan['data_evidence_review']['status'] == 'insufficient_evidence'
    report = wdr._render_report(plan, mode=wdr.MODE_NONE, validation=[], created_issues=[],
                                staged_files=[], blocked_dirty=[])
    assert '数据证据与方案比较' in report
    assert 'baseline_no_kol' in report
    assert 'current_bounded' in report
    assert 'kol_challenger' in report
    assert '证据不足' in report


def test_finalizer_refuses_corrupted_frozen_evidence_before_writing(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    wdr.ACTION_LOG.parent.mkdir(parents=True)
    wdr.ACTION_LOG.write_text('{"date":"2026-09-18"}\n')
    monkeypatch.setattr(wdr.flywheel, 'check_flywheel', lambda **_: _fake_flywheel())
    monkeypatch.setattr(wdr, '_load_sweep_json', lambda: {})
    monkeypatch.setattr(wdr, '_git_status', lambda: [])
    path = tmp_path / 'audit/plan.json'
    plan = wdr.build_plan(as_of=dt.date(2026, 9, 18), output=path)
    item = plan['data_evidence_review']['input_manifest']['files'][0]
    Path(item['snapshot_path']).write_text('tampered')
    import pytest
    with pytest.raises(SystemExit, match='snapshot'):
        wdr.finalize_plan(plan_path=path, mode=wdr.MODE_NONE, validation=[], allow_commit=False)
    assert not wdr.CHANGE_LEDGER.exists()
    assert not (wdr.WEEKLY_DIR / 'weekly_review_2026-09-18.md').exists()
