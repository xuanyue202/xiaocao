from __future__ import annotations

import fcntl
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from xiaocao.live import kol_policy


spec = importlib.util.spec_from_file_location("kol_trading_tick", Path(__file__).resolve().parents[1] / "scripts/kol_trading_tick.py")
tick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tick)
NOW = datetime.fromisoformat("2026-09-07T10:25:00+08:00")


def at(hhmm, day="2026-09-07"):
    return datetime.fromisoformat(f"{day}T{hhmm}:00+08:00")


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def publication(root, identifier="report-1", event="publication_receipt", state="published", relative=None, when=None):
    path = root / (relative or tick.PRODUCTION_LEDGER_PATHS[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"schema_version": 1, "publication_key": identifier, "event": event,
           "occurred_at": (when or NOW - timedelta(minutes=1)).isoformat(),
           "receipt": {"recordState": state, "recordId": identifier,
                       "contentSha256": "a" * 64, "manifestSha256": "b" * 64}}
    row["event_id"] = tick._digest(row)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")
    return path


def positions(root, **changes):
    row = {"book": "B", "code": "600519.XSHG", "shares": 100, "exit_date": None, "exit_price": None, **changes}
    path = root / "output/live/positions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")


def policy(root, *, runtime="paper", identifier="decision-1", when=NOW):
    when = when.astimezone(tick.timezone.utc)
    decision = {
        "schema_version": "kol-trading-decision.v1", "decision_id": identifier,
        "agent_id": "reader", "book": "B", "runtime": runtime,
        "as_of": when.isoformat(), "valid_until": (when + timedelta(hours=2)).isoformat(),
        "source_refs": [{"report_id": "report-1", "content_sha256": "a" * 64, "author_id": "xiaocao",
                         "source_published_at": (when - timedelta(hours=1)).isoformat(),
                         "received_at": (when - timedelta(minutes=1)).isoformat()}],
        "buy_scale": 1.0, "skip_codes": [], "exit_codes": [], "rationale": "Reviewed context.",
        "invalidation_conditions": ["Reassess current evidence."],
        "current_checks": [{"claim": "Bounded current fact.", "observed_at": when.isoformat(),
                            "evidence_ref": "fixture:current", "verdict": "supports"}],
    }
    review = {"decision_sha256": kol_policy.decision_sha256(decision), "status": "approved",
              "reviewer_agent_id": "reviewer", "reviewed_at": when.isoformat(),
              "coverage_complete": True, "source_fidelity": True, "applicability_checked": True,
              "counterevidence_checked": True}
    # Assemble the already-published local fixture; never invoke a business writer.
    receipt = {"status": "published", "decision_id": identifier,
               "decision_sha256": kol_policy.decision_sha256(decision),
               "review_sha256": kol_policy.decision_sha256(review), "book": "B", "runtime": runtime,
               "published_at": when.isoformat()}
    record = {"schema_version": "kol-trading-decision-record.v1", "decision": decision,
              "review": review, "receipt": receipt}
    record["record_sha256"] = kol_policy.decision_sha256(record)
    store = root / "output/live/kol_policy/decisions"
    write_json(store / f"{identifier}.json", record)
    (store / ".lock").touch()
    return store


def finish(root, claim, outcome="completed", now=NOW):
    return tick.ack(root, token=claim["token"], outcome=outcome, now=now)


@pytest.mark.parametrize("hhmm", ["10:25", "10:55", "13:25", "13:55"])
def test_original_sparse_slots_always_request_regular_monitor(tmp_path, hhmm):
    claim = tick.poll(tmp_path, now=at(hhmm))
    assert claim["status"] == "run"
    assert claim["regular_monitor"] and not claim["need_semantic_review"]
    assert finish(tmp_path, claim, now=at(hhmm))["status"] == "no_op"
    assert tick.poll(tmp_path, now=at(hhmm))["status"] == "no_op"


@pytest.mark.parametrize("hhmm", ["09:40", "11:25", "13:00", "14:50"])
def test_non_sparse_slots_never_read_production_inputs(tmp_path, monkeypatch, hhmm):
    publication(tmp_path)
    monkeypatch.setattr(tick, "publication_fingerprint", lambda *a: pytest.fail("non-sparse read"))
    result = tick.poll(tmp_path, now=at(hhmm, "2026-09-08"))
    assert result["status"] == "no_op"
    assert result["reason"] == "OUTSIDE_SPARSE_CHECKPOINT"


@pytest.mark.parametrize("hhmm,day", [("09:29", "2026-09-07"), ("09:30", "2026-09-07"),
    ("11:30", "2026-09-07"), ("11:31", "2026-09-07"),
    ("12:30", "2026-09-07"), ("14:51", "2026-09-07"), ("14:55", "2026-09-07"),
    ("10:25", "2026-09-05"), ("10:25", "2026-09-06")])
def test_outside_candidates_never_reads_production_inputs(tmp_path, monkeypatch, hhmm, day):
    monkeypatch.setattr(tick, "publication_fingerprint", lambda *a: pytest.fail("out-of-window read"))
    assert tick.poll(tmp_path, now=at(hhmm, day))["status"] == "no_op"


def test_empty_extra_tick_is_local_no_op_and_creates_no_claim(tmp_path):
    result = tick.poll(tmp_path, now=at("10:00"))
    assert result["status"] == "no_op"
    assert not result["need_semantic_review"] and not result["regular_monitor"]
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


def test_raw_prepared_and_test_registry_never_trigger_semantic_work(tmp_path):
    publication(tmp_path, event="publication_prepared")
    publication(tmp_path, state="draft")
    publication(tmp_path, relative="output/live/test_registry/publications/events.jsonl")
    publication(tmp_path, relative="output/live/kol_daily/captures/events.jsonl")
    result = tick.poll(tmp_path, now=NOW)
    assert result["status"] == "run"
    assert result["regular_monitor"] and not result["need_semantic_review"]


def test_new_live_morning_snapshot_wakes_observer_without_formal_review(tmp_path, monkeypatch):
    snapshots = [{"schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
                  "status": "available", "mode": "live", "day": "2026-09-07",
                  "session": "s", "revision": 1, "observed_at": NOW.isoformat(),
                  "expires_at": (NOW + timedelta(hours=1)).isoformat(), "through_sec": 120,
                  "views": [], "source": {"content_sha256": "a" * 64,
                  "source_sha256": "b" * 64}, "gaps": [], "conflicts": [],
                  "read_at": NOW.isoformat()}]
    monkeypatch.setattr(tick, "read_current_live", lambda *a, **k: dict(snapshots[0]))
    claim = tick.poll(tmp_path, now=NOW)
    assert claim["need_semantic_review"] is False
    assert claim["morning_observation_required"] is True
    assert claim["morning_snapshot_status"] == "available"
    assert claim["morning_support"]["morning_input_command"][-1] == claim["morning_snapshot_fingerprint"]
    assert "semantic_support" not in claim
    finish(tmp_path, claim)
    unchanged = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert unchanged["need_semantic_review"] is False


def test_snapshot_arriving_during_claim_waits_for_next_sparse_slot(tmp_path, monkeypatch):
    snapshot = {"schema_version": "xiaocao-morning-decision-input.v1", "authority": 0,
                "status": "missing", "mode": "live", "day": "2026-09-07",
                "views": [], "gaps": ["NO_CURRENT_LIVE_SNAPSHOT"], "conflicts": []}
    monkeypatch.setattr(tick, "read_current_live", lambda *a, **k: dict(snapshot))
    first = tick.poll(tmp_path, now=NOW)
    snapshot.update(status="available", session="s", revision=1,
                    observed_at=NOW.isoformat(), expires_at=(NOW + timedelta(hours=1)).isoformat(),
                    through_sec=120, source={"content_sha256": "a" * 64, "source_sha256": "b" * 64},
                    gaps=[])
    running = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert running["reason"] == "RUNNING_CLAIM" and running["token"] == first["token"]
    finish(tmp_path, first)
    second = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert second["need_semantic_review"] is False
    assert second["morning_observation_required"] is True


@pytest.mark.parametrize("outcome", ["completed", "degraded"])
def test_publication_cursor_advances_only_on_matching_terminal_ack(tmp_path, outcome):
    publication(tmp_path)
    claim = tick.poll(tmp_path, now=NOW)
    assert claim["status"] == "run"
    assert finish(tmp_path, {"token": "f" * 64})["status"] == "reconcile_required"
    assert tick.poll(tmp_path, now=NOW + timedelta(days=100))["token"] == claim["token"]
    assert finish(tmp_path, claim, outcome)["status"] == "no_op"
    assert finish(tmp_path, claim, outcome)["reason"] == "ALREADY_ACKNOWLEDGED"
    assert tick.poll(tmp_path, now=NOW + timedelta(minutes=5))["status"] == "no_op"


def test_ack_binds_claimed_fingerprint_not_newer_publications(tmp_path):
    publication(tmp_path)
    first = tick.poll(tmp_path, now=NOW)
    publication(tmp_path, "report-2")
    finish(tmp_path, first)
    second = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert second["status"] == "run"
    assert second["fingerprint"] != first["fingerprint"]
    assert finish(tmp_path, first)["reason"] == "ALREADY_ACKNOWLEDGED"
    assert tick.poll(tmp_path, now=NOW)["token"] == second["token"]


def test_expired_policy_requires_same_runtime_explicit_open_positions_and_ack(tmp_path):
    policy(tmp_path)
    finish(tmp_path, tick.poll(tmp_path, now=NOW))
    no_position = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert no_position["regular_monitor"] and not no_position["need_semantic_review"]
    finish(tmp_path, no_position, now=NOW + timedelta(minutes=30))
    positions(tmp_path)
    assert tick.poll(tmp_path, now=NOW + timedelta(hours=1))["status"] == "no_op"
    claim = tick.poll(tmp_path, now=NOW + timedelta(hours=3))
    assert claim["status"] == "run" and claim["need_semantic_review"]
    assert claim["regular_monitor"]
    finish(tmp_path, claim, "degraded", NOW + timedelta(hours=3))
    regular = tick.poll(tmp_path, now=NOW + timedelta(hours=3, minutes=30))
    assert regular["regular_monitor"] and not regular["need_semantic_review"]


@pytest.mark.parametrize("changes", [{"book": "T"}, {"book": None}, {"shares": 0},
    {"exit_date": "2026-09-07"}, {"exit_price": 10}, {"shares": float("nan")}])
def test_non_open_or_non_b_positions_do_not_wake_stale_review(tmp_path, changes):
    policy(tmp_path)
    finish(tmp_path, tick.poll(tmp_path, now=NOW))
    positions(tmp_path, **changes)
    result = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert result["regular_monitor"] and not result["need_semantic_review"]


def test_paper_positions_do_not_wake_live_only_decision(tmp_path):
    policy(tmp_path, runtime="live")
    finish(tmp_path, tick.poll(tmp_path, now=NOW))
    positions(tmp_path)
    result = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert result["regular_monitor"] and not result["need_semantic_review"]


def test_nonblocking_claim_fence_allows_only_one_dispatch(tmp_path):
    publication(tmp_path)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: tick.poll(tmp_path, now=NOW), range(6)))
    assert sum(row["status"] == "run" for row in results) == 1
    assert all(row["status"] in ("run", "reconcile_required") for row in results)


def test_held_policy_writer_is_nonblocking(tmp_path):
    store = policy(tmp_path)
    positions(tmp_path)
    with (store / ".lock").open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert tick.poll(tmp_path, now=NOW + timedelta(minutes=30))["status"] == "reconcile_required"


def test_reconcile_requires_explicit_exact_terminal_confirmation(tmp_path):
    publication(tmp_path)
    claim = tick.poll(tmp_path, now=NOW)
    assert tick.reconcile(tmp_path, token=claim["token"], outcome="completed", confirmed_by="timer",
                          evidence_ref="TTL expired", now=NOW)["status"] == "reconcile_required"
    assert tick.reconcile(tmp_path, token=claim["token"], outcome="completed", confirmed_by="root",
                          evidence_ref="", now=NOW)["status"] == "reconcile_required"
    assert tick.reconcile(tmp_path, token=claim["token"], outcome="degraded", confirmed_by="user",
                          evidence_ref="reviewed-terminal-receipt:123", now=NOW)["status"] == "no_op"
    state = json.loads((tmp_path / tick.STATE_RELATIVE_PATH / "state.json").read_text())
    assert state["last_ack"]["confirmation"]["confirmed_by"] == "user"


def test_tampered_claim_cannot_be_acknowledged_even_if_outer_hash_recomputed(tmp_path):
    publication(tmp_path)
    claim = tick.poll(tmp_path, now=NOW)
    path = tmp_path / tick.STATE_RELATIVE_PATH / "state.json"
    state = json.loads(path.read_text())
    state.pop("state_sha256")
    state["claim"]["cadence_slot"] = "2026-09-07T13:00:00+08:00"
    write_json(path, {**state, "state_sha256": tick._digest(state)})
    assert finish(tmp_path, claim)["status"] == "reconcile_required"


def test_cli_compact_json_and_test_clock_scope(tmp_path, capsys):
    outside = at("10:00")
    assert tick.main(["poll", "--root", str(tmp_path), "--now", outside.isoformat()]) == 0
    output = capsys.readouterr().out
    assert output.count("\n") == 1 and json.loads(output)["status"] == "no_op"
    assert tick.main(["poll", "--now", NOW.isoformat()]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "reconcile_required"
    assert tick.main(["poll", "--root", str(tmp_path), "--now", "2026-09-07T10:00:00"]) == 2


@pytest.mark.parametrize("early,target", [("10:20", "10:25"), ("10:53", "10:55"),
                                          ("13:24", "13:25"), ("13:54", "13:55")])
def test_scheduled_cli_prewake_reaches_one_claim_at_business_time(tmp_path, monkeypatch, capsys, early, target):
    from xiaocao import automation_run
    from xiaocao.utils import business_clock

    current = [at(early)]
    sleeps = []
    original_clock = tick._clock
    monkeypatch.setattr(tick, "_clock", lambda now: original_clock(now if now is not None else current[0]))
    monkeypatch.setenv("CODEX_AUTOMATION_ID", "xiaocao-intraday-monitor-05")
    monkeypatch.setenv("CODEX_THREAD_ID", "original-owner")
    monkeypatch.setattr(automation_run, "validate_scheduler_header", lambda *a, **k: {"thread_id": "original-owner"})

    def advance(seconds):
        assert 0 < seconds <= 60
        sleeps.append(seconds)
        current[0] += timedelta(seconds=seconds)

    def publication_after_gate(*args):
        assert current[0] >= at(target), "support read before legal checkpoint"
        return tick._digest([])

    monkeypatch.setattr(business_clock.clock, "sleep", advance)
    monkeypatch.setattr(tick, "publication_fingerprint", publication_after_gate)
    assert tick.main(["poll", "--root", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "run" and result["cadence_slot"] == at(target).isoformat()
    assert sum(sleeps) == (at(target) - at(early)).total_seconds()
    assert tick.main(["poll", "--root", str(tmp_path)]) == 2
    second = json.loads(capsys.readouterr().out)
    assert second["reason"] == "RUNNING_CLAIM" and second["token"] == result["token"]


@pytest.mark.parametrize("hhmm,day,identity,test_clock", [
    ("10:19", "2026-09-07", True, False), ("14:44", "2026-09-07", True, False),
    ("10:24", "2026-09-05", True, False), ("10:24", "2026-09-07", False, False),
    ("10:24", "2026-09-07", True, True),
])
def test_cli_prewake_does_not_expand_wait_authority(tmp_path, monkeypatch, capsys, hhmm, day, identity, test_clock):
    from xiaocao import automation_run
    from xiaocao.utils import business_clock

    original_clock = tick._clock
    moment = at(hhmm, day)
    monkeypatch.setattr(tick, "_clock", lambda now: original_clock(now if now is not None else moment))
    monkeypatch.delenv("CODEX_AUTOMATION_ID", raising=False)
    if identity:
        monkeypatch.setenv("CODEX_AUTOMATION_ID", "xiaocao-intraday-monitor-05")
        monkeypatch.setattr(automation_run, "validate_scheduler_header", lambda *a, **k: {})
    monkeypatch.setattr(business_clock.clock, "sleep", lambda seconds: pytest.fail("unauthorized wait"))
    argv = ["poll", "--root", str(tmp_path)]
    if test_clock:
        argv += ["--now", moment.isoformat()]
    assert tick.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_op"


def test_cli_invalid_scheduler_header_cannot_wait_or_claim(tmp_path, monkeypatch, capsys):
    from xiaocao import automation_run
    from xiaocao.utils import business_clock

    monkeypatch.setenv("CODEX_AUTOMATION_ID", "foreign-automation")
    monkeypatch.setattr(business_clock.clock, "sleep", lambda seconds: pytest.fail("unverified wait"))

    def deny(*args, **kwargs):
        raise ValueError("INITIAL_SCHEDULER_ID_MISMATCH")

    monkeypatch.setattr(automation_run, "validate_scheduler_header", deny)
    assert tick.main(["poll", "--root", str(tmp_path)]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "reconcile_required"
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


def test_cli_prewake_date_rollover_fails_before_claim(tmp_path, monkeypatch):
    from xiaocao import automation_run
    from xiaocao.utils import business_clock

    current = [at("13:54")]
    original_clock = tick._clock
    monkeypatch.setattr(tick, "_clock", lambda now: original_clock(now if now is not None else current[0]))
    monkeypatch.setenv("CODEX_AUTOMATION_ID", "xiaocao-intraday-monitor-05")
    monkeypatch.setattr(automation_run, "validate_scheduler_header", lambda *a, **k: {})
    monkeypatch.setattr(business_clock.clock, "sleep", lambda seconds: current.__setitem__(0, current[0] + timedelta(days=1)))
    with pytest.raises(RuntimeError, match="BUSINESS_WAIT_SESSION_CHANGED"):
        tick.main(["poll", "--root", str(tmp_path)])
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


def test_cli_prewake_rollover_before_wait_initial_clock_cannot_claim_new_day(tmp_path, monkeypatch, capsys):
    from xiaocao import automation_run
    from xiaocao.utils import business_clock

    old = at("13:54")
    new = at("13:55") + timedelta(days=1)
    reads = iter([old, old])
    original_clock = tick._clock
    monkeypatch.setattr(tick, "_clock", lambda now: original_clock(now if now is not None else next(reads, new)))
    monkeypatch.setenv("CODEX_AUTOMATION_ID", "xiaocao-intraday-monitor-05")
    monkeypatch.setattr(automation_run, "validate_scheduler_header", lambda *a, **k: {})
    monkeypatch.setattr(business_clock.clock, "sleep", lambda seconds: pytest.fail("already on new day"))
    assert tick.main(["poll", "--root", str(tmp_path)]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "reconcile_required"
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


def test_sparse_monitor_and_publication_review_share_one_claim(tmp_path):
    publication(tmp_path)
    claim = tick.poll(tmp_path, now=at("10:25"))
    assert claim["status"] == "run"
    assert claim["regular_monitor"] and claim["need_semantic_review"]
    state = json.loads((tmp_path / tick.STATE_RELATIVE_PATH / "state.json").read_text())
    persisted = dict(state["claim"])
    token = persisted.pop("token")
    assert token == claim["token"] == tick._digest(persisted)


def test_claim_commit_followed_by_crash_is_not_replayed(tmp_path, monkeypatch):
    publication(tmp_path)
    save = tick._save

    def save_then_crash(*args):
        save(*args)
        raise OSError("injected crash after durable claim")

    monkeypatch.setattr(tick, "_save", save_then_crash)
    assert tick.poll(tmp_path, now=NOW)["status"] == "reconcile_required"
    monkeypatch.setattr(tick, "_save", save)
    result = tick.poll(tmp_path, now=NOW + timedelta(days=90))
    assert result["reason"] == "RUNNING_CLAIM"
    assert result["token"]


def test_pending_state_commit_never_creates_another_claim(tmp_path):
    publication(tmp_path)
    directory = tmp_path / tick.STATE_RELATIVE_PATH
    directory.mkdir(parents=True)
    (directory / ".pending-crash").write_text("partial")
    assert tick.poll(tmp_path, now=NOW)["status"] == "reconcile_required"
    assert not (directory / "state.json").exists()


def test_nonterminal_or_conflicting_ack_does_not_advance_cursor(tmp_path):
    publication(tmp_path)
    claim = tick.poll(tmp_path, now=NOW)
    path = tmp_path / tick.STATE_RELATIVE_PATH / "state.json"
    before = path.read_bytes()
    for outcome in ("running", "dispatched", "failed", "unknown"):
        assert finish(tmp_path, claim, outcome)["status"] == "reconcile_required"
        assert path.read_bytes() == before
    finish(tmp_path, claim)
    before = path.read_bytes()
    assert finish(tmp_path, claim, "degraded")["status"] == "reconcile_required"
    assert path.read_bytes() == before


def test_prepared_append_after_ack_does_not_change_publication_cursor(tmp_path):
    publication(tmp_path)
    finish(tmp_path, tick.poll(tmp_path, now=NOW))
    publication(tmp_path, "raw-new-item", event="publication_prepared")
    result = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert result["regular_monitor"] and not result["need_semantic_review"]


def test_corrupt_ledger_fails_closed_without_a_work_claim(tmp_path):
    path = publication(tmp_path)
    path.write_text(path.read_text().replace('"published"', '"superseded"'))
    assert tick.poll(tmp_path, now=NOW)["status"] == "reconcile_required"
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


def live_positions(root, closed=False):
    rows = []
    for index, side in enumerate(["BUY", "SELL"] if closed else ["BUY"]):
        row = {"evidence_kind": "book_b_ownership", "kind": "fill_observed", "book": "B",
               "environment": "live", "logical_account_id": "primary", "code": "600519.XSHG",
               "side": side, "shares": 100, "fill_price": 10, "plan_id": f"plan-{index}",
               "plan_hash": "a" * 64, "cumulative_filled_shares": 100,
               "fill_notional": 1_000, "cumulative_fill_notional": 1_000,
               "source_execution_event_id": f"execution-{index}",
               "previous_hash": rows[-1]["event_hash"] if rows else None}
        row["event_hash"] = tick._digest(row)
        rows.append(row)
    path = root / "output/live/book_b_live_execution/book_b_ownership_evidence.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.mark.parametrize("closed,semantic", [(False, True), (True, False)])
def test_live_owned_open_positions_reassess_only_after_explicit_expiry(tmp_path, closed, semantic):
    policy(tmp_path, runtime="live")
    finish(tmp_path, tick.poll(tmp_path, now=NOW))
    live_positions(tmp_path, closed)
    assert tick.poll(tmp_path, now=NOW + timedelta(minutes=20))["status"] == "no_op"
    still_valid = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert still_valid["status"] == "run" and still_valid["regular_monitor"]
    assert not still_valid["need_semantic_review"]
    finish(tmp_path, still_valid, now=NOW + timedelta(minutes=30))
    result = tick.poll(tmp_path, now=NOW + timedelta(hours=3))
    assert result["status"] == "run" and result["regular_monitor"]
    assert result["need_semantic_review"] == semantic


def test_newer_fresh_decision_does_not_resurrect_old_expired_decision(tmp_path):
    positions(tmp_path)
    policy(tmp_path)
    policy(tmp_path, identifier="decision-2", when=NOW + timedelta(minutes=30))
    result = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert result["status"] == "run" and result["decision_changed"]
    assert not result["need_semantic_review"]


def test_claim_binds_owner_for_one_bounded_task_status_read(tmp_path):
    publication(tmp_path)
    claim = tick.poll(tmp_path, now=NOW, owner_thread_id="thread-owner")
    assert claim["owner_thread_id"] == "thread-owner"

    duplicate = tick.poll(
        tmp_path,
        now=NOW + timedelta(minutes=30),
        owner_thread_id="thread-duplicate",
    )
    assert duplicate["status"] == "reconcile_required"
    assert duplicate["reason"] == "RUNNING_CLAIM"
    assert duplicate["owner_thread_id"] == "thread-owner"
    assert duplicate["claimed_at"]


def test_state_directory_symlink_does_not_write_outside_tick_store(tmp_path):
    other = tmp_path / "unrelated"
    other.mkdir()
    link = tmp_path / tick.STATE_RELATIVE_PATH
    link.parent.mkdir(parents=True)
    link.symlink_to(other, target_is_directory=True)
    assert tick.poll(tmp_path, now=NOW)["status"] == "reconcile_required"
    assert not list(other.iterdir())


@pytest.mark.parametrize("runtime", ["paper", "live", "both"])
def test_new_fresh_decision_wakes_next_tick_without_another_semantic_review(tmp_path, runtime):
    policy(tmp_path, runtime=runtime)
    claim = tick.poll(tmp_path, now=NOW)
    assert claim["status"] == "run" and claim["decision_changed"]
    assert not claim["need_semantic_review"] and claim["regular_monitor"]
    finish(tmp_path, claim)
    assert tick.poll(tmp_path, now=NOW + timedelta(minutes=5))["status"] == "no_op"


def test_review_completed_during_source_claim_is_consumed_by_later_tick(tmp_path):
    publication(tmp_path)
    source_claim = tick.poll(tmp_path, now=NOW)
    assert source_claim["need_semantic_review"] and not source_claim["decision_changed"]
    policy(tmp_path, when=NOW + timedelta(minutes=1))
    finish(tmp_path, source_claim, now=NOW + timedelta(minutes=2))
    # No second monitor within the first claim's cadence slot.
    assert tick.poll(tmp_path, now=NOW + timedelta(minutes=3))["status"] == "no_op"
    consumer_claim = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert consumer_claim["status"] == "run" and consumer_claim["decision_changed"]
    assert consumer_claim["fingerprint"] == source_claim["fingerprint"]
    assert consumer_claim["decision_fingerprint"] != source_claim["decision_fingerprint"]
    assert not consumer_claim["need_semantic_review"]


def test_ack_freezes_both_fingerprints_when_sources_and_decisions_arrive_during_work(tmp_path):
    publication(tmp_path)
    policy(tmp_path)
    first = tick.poll(tmp_path, now=NOW)
    publication(tmp_path, "report-2")
    policy(tmp_path, identifier="decision-2", when=NOW + timedelta(minutes=1))
    finish(tmp_path, first, "degraded", NOW + timedelta(minutes=2))
    state = json.loads((tmp_path / tick.STATE_RELATIVE_PATH / "state.json").read_text())
    assert state["cursor"]["fingerprint"] == first["fingerprint"]
    assert state["cursor"]["decision_fingerprint"] == first["decision_fingerprint"]
    second = tick.poll(tmp_path, now=NOW + timedelta(minutes=30))
    assert second["status"] == "run" and second["decision_changed"] and second["need_semantic_review"]
    assert second["fingerprint"] != first["fingerprint"]
    assert second["decision_fingerprint"] != first["decision_fingerprint"]
    finish(tmp_path, second, now=NOW + timedelta(minutes=30))
    assert tick.poll(tmp_path, now=NOW + timedelta(minutes=35))["status"] == "no_op"


@pytest.mark.parametrize("hhmm", ["09:35", "09:39", "09:45", "09:49", "09:55", "09:59",
                                  "14:25", "14:29", "14:55", "14:59"])
def test_other_automation_slots_never_read_sources_or_decisions(tmp_path, monkeypatch, hhmm):
    monkeypatch.setattr(tick, "publication_fingerprint", lambda *a: pytest.fail("non-sparse source read"))
    monkeypatch.setattr(tick, "_decision_inputs", lambda *a: pytest.fail("non-sparse decision read"))
    result = tick.poll(tmp_path, now=at(hhmm))
    assert (result["status"], result["reason"]) == ("no_op", "OUTSIDE_SPARSE_CHECKPOINT")
    assert not result["regular_monitor"] and not result["need_semantic_review"]
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


def test_morning_source_and_decision_changes_wait_for_1025_without_ack(tmp_path):
    publication(tmp_path, when=at("09:29"))
    policy(tmp_path, when=at("09:29"))
    for clock in ("09:30", "09:40", "09:55", "10:00", "10:20"):
        assert tick.poll(tmp_path, now=at(clock))["status"] == "no_op"
        assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()
    claim = tick.poll(tmp_path, now=at("10:25"))
    assert claim["status"] == "run" and claim["decision_changed"] and claim["need_semantic_review"]


def test_precheck_slot_preserves_both_acknowledged_cursors(tmp_path):
    publication(tmp_path)
    policy(tmp_path)
    finish(tmp_path, tick.poll(tmp_path, now=NOW))
    publication(tmp_path, "report-2", when=at("14:24"))
    policy(tmp_path, identifier="decision-2", when=at("14:24"))
    path = tmp_path / tick.STATE_RELATIVE_PATH / "state.json"
    before = path.read_bytes()
    assert tick.poll(tmp_path, now=at("14:25"))["reason"] == "OUTSIDE_SPARSE_CHECKPOINT"
    assert path.read_bytes() == before
    claim = tick.poll(tmp_path, now=at("10:25", "2026-09-08"))
    assert claim["status"] == "run" and claim["decision_changed"] and claim["need_semantic_review"]


def test_1130_defers_work_until_afternoon_without_consuming_source(tmp_path):
    publication(tmp_path)
    assert tick.poll(tmp_path, now=at("11:30"))["status"] == "no_op"
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()
    assert tick.poll(tmp_path, now=at("13:00"))["status"] == "no_op"
    assert tick.poll(tmp_path, now=at("13:25"))["status"] == "run"


@pytest.mark.parametrize("hhmm", ["09:30", "09:35", "09:45", "09:55", "11:30", "14:25", "14:55"])
def test_existing_tick_claim_is_never_hidden_by_reserved_or_window_noop(tmp_path, hhmm):
    publication(tmp_path, when=at("09:29"))
    claim = tick.poll(tmp_path, now=at("10:25"))
    result = tick.poll(tmp_path, now=at(hhmm, "2026-09-08"))
    assert result["status"] == "reconcile_required" and result["token"] == claim["token"]


@pytest.mark.parametrize("kind", ["checkpoint", "account"])
def test_existing_live_writer_gets_priority_without_consuming_changes(tmp_path, kind):
    publication(tmp_path, when=at("09:29"))
    state_root = tmp_path / "output/live/book_b_live_execution"
    account = tick.hashlib.sha256(b"primary").hexdigest()[:24]
    path = (state_root / "book_b_live_checkpoint.lock" if kind == "checkpoint"
            else state_root / "account_writer_locks" / f"account-{account}.lock")
    path.parent.mkdir(parents=True)
    with path.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = tick.poll(tmp_path, now=at("10:25"))
        assert (result["status"], result["reason"]) == ("no_op", "LIVE_WRITER_OWNS_CHECKPOINT")
        assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()
    assert tick.poll(tmp_path, now=at("10:55"))["status"] == "run"


def test_unresolved_morning_plan_does_not_start_a_tick_writer_after_time_passes(tmp_path):
    publication(tmp_path)
    path = tmp_path / "output/live/book_b_live_execution/events.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"plan_id": "book-b:morning:BUY", "state": "claimed"}) + "\n")
    for now in (NOW, NOW + timedelta(days=1)):
        result = tick.poll(tmp_path, now=now)
        assert (result["status"], result["reason"]) == ("reconcile_required", "EXISTING_LIVE_PLAN_REQUIRES_OWNER")
        assert result["plan_ids"] == ["book-b:morning:BUY"]
        assert result["owner_identity_status"] == "unavailable"
        assert result["recovery_action"] == "reconcile_only"
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


def open_live_plan(root, *, side="SELL", day="2026-09-04", lot_id="owned-buy"):
    from xiaocao.live.trading_execution import ExecutionReceipt, ExecutionState, ExecutionStore, TradePlan

    plan = TradePlan(
        plan_id=f"book-b:{day}:000001.XSHE:{side}:test", strategy_run_id="test",
        snapshot_ref="freeze#1", strategy_sha="a" * 40, trade_date=day,
        book="B", logical_account_id="primary", environment="live",
        code="000001.XSHE", name="fixture", side=side, shares=100,
        limit_price=10, basket_price=None, market_guard_status="ok",
        created_at=at("10:00", day), recovery_deadline=at("14:57", day),
        owned_lot_id=lot_id,
    )
    state = root / "output/live/book_b_live_execution"
    path = state / "plan_intents" / (tick._digest(plan.plan_id) + ".json")
    write_json(path, {"schema_version": 1, "plan_id": plan.plan_id,
                      "plan_hash": plan.plan_hash, "plan": plan.canonical_payload()})
    ExecutionStore(state / "events.jsonl").append(plan=plan,
        receipt=ExecutionReceipt(plan.plan_id, plan.plan_hash, ExecutionState.UNKNOWN,
                                 remaining_shares=100, next_action="reconcile_only"))
    return plan, path


@pytest.mark.app_simulation
def test_prior_day_sell_allows_current_monitors_without_replaying_old_claim(tmp_path):
    publication(tmp_path)
    plan, _ = open_live_plan(tmp_path)
    event_path = tmp_path / "output/live/book_b_live_execution/events.jsonl"
    before = event_path.read_bytes()
    result = tick.poll(tmp_path, now=NOW, owner_thread_id="sparse-owner")
    assert result["status"] == "run" and result["regular_monitor"]
    assert result["deferred_reconcile_plan_ids"] == [plan.plan_id]
    state = json.loads((tmp_path / tick.STATE_RELATIVE_PATH / "state.json").read_text())
    assert state["claim"]["deferred_reconcile_plan_ids"] == [plan.plan_id]
    assert event_path.read_bytes() == before
    assert tick.poll(tmp_path, now=at("10:55"))["reason"] == "RUNNING_CLAIM"


@pytest.mark.app_simulation
@pytest.mark.parametrize("side,day,lot_id", [
    ("SELL", "2026-09-07", "owned-buy"),
    ("SELL", "2026-09-08", "owned-buy"),
    ("BUY", "2026-09-07", None),
    ("SELL", "2026-09-04", None),
])
def test_current_future_buy_or_unbound_plan_still_fences_tick(tmp_path, side, day, lot_id):
    publication(tmp_path)
    plan, _ = open_live_plan(tmp_path, side=side, day=day, lot_id=lot_id)
    result = tick.poll(tmp_path, now=NOW)
    assert result["reason"] == "EXISTING_LIVE_PLAN_REQUIRES_OWNER"
    assert result["plan_ids"] == [plan.plan_id]
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


@pytest.mark.app_simulation
def test_prior_day_sell_cannot_hide_an_independent_current_claim(tmp_path):
    publication(tmp_path)
    old, _ = open_live_plan(tmp_path)
    current, _ = open_live_plan(tmp_path, side="BUY", day="2026-09-07", lot_id=None)
    result = tick.poll(tmp_path, now=NOW)
    assert result["reason"] == "EXISTING_LIVE_PLAN_REQUIRES_OWNER"
    assert result["plan_ids"] == [current.plan_id]
    assert old.plan_id not in result["plan_ids"]


@pytest.mark.app_simulation
def test_tampered_prior_day_sell_still_fails_closed(tmp_path):
    publication(tmp_path)
    _, path = open_live_plan(tmp_path)
    payload = json.loads(path.read_text())
    payload["plan"]["shares"] = 200
    write_json(path, payload)
    assert tick.poll(tmp_path, now=NOW)["reason"] == "LOCAL_GATE_READBACK_REQUIRED"
    assert not (tmp_path / tick.STATE_RELATIVE_PATH / "state.json").exists()


@pytest.mark.app_simulation
def test_original_archive_supplies_exact_owner_without_granting_recovery(tmp_path):
    plan,_=open_live_plan(tmp_path,side='BUY',day='2026-09-07',lot_id=None)
    archive=tmp_path/'output/live/book_b_live_execution/runs/history/2026-09-07-original.json'
    value={'run_id':archive.stem,'trade_date':plan.trade_date,'persisted_plan_ids':[plan.plan_id],
        'runner_identity':{'automation_id':'xiaocao-book-b-live-morning','owner_thread_id':'original','runner_pid':123},
        'execution_receipts':[{'plan_id':plan.plan_id,'plan_hash':plan.plan_hash}],
        'status':'unresolved','preparation_deadline':'2026-09-07T09:35:00+08:00'}
    write_json(archive,value)
    result=tick.poll(tmp_path,now=NOW)
    assert result['owner_thread_id']=='original' and result['recovery_action']=='reconcile_only'
    assert result['original_owner_evidence'][0]['archive_sha256']==tick.hashlib.sha256(archive.read_bytes()).hexdigest()
    value['execution_receipts'][0]['plan_hash']='f'*64;write_json(archive,value)
    assert tick.poll(tmp_path,now=NOW)['owner_identity_status']=='unavailable'


@pytest.mark.app_simulation
def test_app_fence_runs_independent_paper_once_without_app_kol_or_tick_ack(tmp_path,monkeypatch):
    open_live_plan(tmp_path,side='BUY',day='2026-09-07',lot_id=None)
    import xiaocao.automation_run as identity
    monkeypatch.setattr(identity,'validate_scheduler_header',lambda *a,**k:{'thread_id':'owner'})
    calls=[]
    class Done:returncode=0
    monkeypatch.setattr(tick.subprocess,'run',lambda command,**kw:calls.append(command) or Done())
    result=tick.run_independent_paper(tmp_path,tick.poll(tmp_path,now=NOW),now=NOW)
    assert result['checkpoint_coverage']=={'paper':'completed','app':'blocked'}
    assert len(calls)==1 and calls[0][-2:]==[str(tmp_path/'scripts/live_monitor.py'),'--execute-sells']
    claim=json.loads(Path(result['paper_checkpoint_path']).read_text())
    assert claim['kol']==claim['research']=='not_run'
    next_poll=tick.poll(tmp_path,now=NOW)
    assert next_poll['reason']=='PAPER_ONLY_CHECKPOINT_RECORDED'
    assert tick.run_independent_paper(tmp_path,next_poll,now=NOW)==next_poll
    assert len(calls)==1 and not (tmp_path/tick.STATE_RELATIVE_PATH/'state.json').exists()


@pytest.mark.app_simulation
def test_paper_checkpoint_fenced_identity_or_interrupted_claim_never_replays(tmp_path,monkeypatch):
    open_live_plan(tmp_path,side='BUY',day='2026-09-07',lot_id=None)
    import xiaocao.automation_run as identity
    def denied(*a,**k):raise ValueError('INITIAL_SCHEDULER_ID_MISMATCH')
    monkeypatch.setattr(identity,'validate_scheduler_header',denied)
    monkeypatch.setattr(tick.subprocess,'run',lambda *a,**k:pytest.fail('must not start child'))
    result=tick.poll(tmp_path,now=NOW)
    with pytest.raises(ValueError,match='SCHEDULER'):
        tick.run_independent_paper(tmp_path,result,now=NOW)
    monkeypatch.setattr(identity,'validate_scheduler_header',lambda *a,**k:{'thread_id':'owner'})
    path=tmp_path/tick.STATE_RELATIVE_PATH/'paper_checkpoints'/ (NOW.isoformat().replace(':','')+'.json')
    write_json(path,{'status':'claimed'})
    assert tick.poll(tmp_path,now=NOW)['checkpoint_coverage']['paper']=='claimed'
