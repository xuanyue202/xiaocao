#!/usr/bin/env python3
"""Point-in-time Xiaocao morning snapshot replay; never writes live state."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.kol.morning_snapshot import read_replay_revision
from xiaocao.live import kol_policy
from xiaocao.live.book_b_workflow import adjudicate_book_b
from xiaocao.live.trading_runner import frozen_rows_digest
from xiaocao.runner_recovery import _hash, _write


TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_INBOX = Path.home() / ".local" / "share" / "xiaocao-morning-inbox"


def _json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("REPLAY_JSON_OBJECT_REQUIRED")
    return value


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


def _private_output(path: Path, inbox_root: Path) -> Path:
    resolved = path.resolve()
    allowed = (inbox_root / "simulations").resolve()
    if resolved != allowed and allowed not in resolved.parents:
        raise ValueError("REPLAY_PRIVATE_OUTPUT_ROOT_REQUIRED")
    return resolved


def _freeze(rows: list[dict], run: dict) -> dict:
    receipt = run["strategy_adjudication"]["freeze"]
    if receipt["snapshot_row_count"] != len(rows):
        raise ValueError("REPLAY_FREEZE_ROW_COUNT_MISMATCH")
    return receipt


def _effects(case: dict) -> dict:
    value = case.get("formal_effect_proposal")
    if not isinstance(value, dict):
        raise ValueError("REPLAY_MODEL_EFFECTS_REQUIRED")
    return {
        "eligible_codes": value.get("eligible_codes") or [],
        "wait": value.get("wait") is True,
        "skip_codes": value.get("skip_codes") or [],
        "mode_overrides": value.get("mode_overrides") or [],
    }


def _model_cases(path: Path, *, freeze_sha: str, request_sha: str,
                 snapshot_sha: str | None, frozen_codes: list[str]) -> tuple[dict, dict, dict]:
    value = _json(path)
    receipt = value.get("execution_receipt")
    if not isinstance(receipt, dict):
        raise ValueError("REPLAY_MODEL_EXECUTION_RECEIPT_REQUIRED")
    unsigned_receipt = {key: item for key, item in receipt.items() if key != "receipt_sha256"}
    if (
        receipt.get("schema_version") != "codex-shadow-model-readback.v1"
        or receipt.get("authority") != 0
        or receipt.get("actual_dispatch") != "observed"
        or receipt.get("provider") != "codex_remote"
        or not isinstance(receipt.get("thread_id"), str)
        or not isinstance(receipt.get("turn_id"), str)
        or not isinstance(receipt.get("model"), str)
        or receipt.get("reasoning_effort") != "xhigh"
        or receipt.get("readback") != "independent_codex_remote_thread_turn"
        or receipt.get("receipt_sha256") != _canonical_sha256(unsigned_receipt)
    ):
        raise ValueError("REPLAY_MODEL_EXECUTION_RECEIPT_INVALID")
    cases = value.get("cases")
    if not isinstance(cases, list) or len(cases) != 2:
        raise ValueError("REPLAY_MODEL_TWO_CASES_REQUIRED")
    by_name = {case.get("case"): case for case in cases if isinstance(case, dict)}
    if set(by_name) != {"A", "B"} or any(case.get("authority") != 0 for case in cases):
        raise ValueError("REPLAY_MODEL_CASE_INVALID")
    expected = {"A": None, "B": snapshot_sha}
    for name, case in by_name.items():
        binding = case.get("input_bindings") or {}
        order = case.get("candidate_order")
        if (binding.get("freeze_sha") != freeze_sha
                or binding.get("request_sha") != request_sha
                or binding.get("snapshot_sha") != expected[name]
                or not isinstance(order, list) or len(order) != len(set(order))
                or set(order) != set(frozen_codes)):
            raise ValueError("REPLAY_MODEL_INPUT_BINDING_MISMATCH")
        _effects(case)
    delta = value.get("delta")
    if not isinstance(delta, dict) or delta.get("authority") != 0:
        raise ValueError("REPLAY_MODEL_DELTA_INVALID")
    result_sha = _canonical_sha256({"cases": cases, "delta": delta})
    if receipt.get("result_object_sha256") != result_sha:
        raise ValueError("REPLAY_MODEL_RESULT_READBACK_MISMATCH")
    return by_name["A"], by_name["B"], delta


def build(args: argparse.Namespace) -> dict:
    output_dir = _private_output(args.output_dir, args.inbox_root)
    request = _json(args.request)
    run = _json(args.run)
    rows = _rows(args.freeze)
    freeze = _freeze(rows, run)
    raw_sha = hashlib.sha256(args.freeze.read_bytes()).hexdigest()
    if (frozen_rows_digest(rows) != freeze["snapshot_sha256"]
            or raw_sha != freeze["snapshot_raw_sha256"]
            or request.get("freeze_sha256") != freeze["snapshot_sha256"]):
        raise ValueError("REPLAY_FREEZE_HASH_MISMATCH")
    decision_at = datetime.fromisoformat(request["requested_at"])
    recording_start = datetime.fromisoformat(args.recording_start)
    if decision_at.tzinfo is None or recording_start.tzinfo is None:
        raise ValueError("REPLAY_AWARE_CLOCK_REQUIRED")
    dates = {
        args.date, request.get("trade_date"), run.get("trade_date"), freeze.get("market_date"),
        decision_at.astimezone(TZ).date().isoformat(),
        recording_start.astimezone(TZ).date().isoformat(),
        *(row.get("date") for row in rows),
    }
    if dates != {args.date}:
        raise ValueError("REPLAY_DATE_BINDING_MISMATCH")
    revision_dir = (args.inbox_root / "state" / "replay" / args.date
                    / args.session / "revisions")
    revision_numbers = []
    for path in sorted(revision_dir.glob("*.json")):
        try:
            revision_numbers.append(int(path.name.split("-", 1)[0]))
        except (ValueError, IndexError) as exc:
            raise ValueError("REPLAY_REVISION_FILENAME_INVALID") from exc
    if not revision_numbers or revision_numbers != list(range(1, len(revision_numbers) + 1)):
        raise ValueError("REPLAY_REVISION_SEQUENCE_INVALID")
    revisions = [read_replay_revision(
        args.date, session=args.session, revision=revision, as_of=decision_at,
        root=args.inbox_root) for revision in revision_numbers]
    source_shas = {snapshot["source"]["source_sha256"] for snapshot in revisions}
    through = [float(snapshot["through_sec"]) for snapshot in revisions]
    if len(source_shas) != 1 or any(right <= left for left, right in zip(through, through[1:])):
        raise ValueError("REPLAY_REVISION_CHAIN_INVALID")
    if not revisions:
        raise ValueError("REPLAY_REVISIONS_REQUIRED")
    scenarios = []
    selected_by_latency: dict[int, dict | None] = {}
    uncertainty = timedelta(seconds=args.clock_uncertainty_seconds)
    for latency in args.latencies:
        candidates = []
        boundary = []
        for snapshot in revisions:
            available_at = recording_start + timedelta(
                seconds=float(snapshot["through_sec"]) + latency)
            row = {
                "revision": snapshot["revision"], "through_sec": snapshot["through_sec"],
                "available_at": available_at.isoformat(),
            }
            if available_at <= decision_at - uncertainty:
                candidates.append((snapshot, row))
            elif abs((available_at - decision_at).total_seconds()) <= args.clock_uncertainty_seconds:
                boundary.append(row)
        selected = candidates[-1][0] if candidates else None
        selected_by_latency[latency] = selected
        scenarios.append({
            "latency_seconds": latency,
            "latest_robust_revision": selected["revision"] if selected else None,
            "latest_robust_content_sha256": (
                selected["source"]["content_sha256"] if selected else None),
            "boundary_uncertain": boundary,
        })
    policy = kol_policy.load_decision(args.policy_root, "B", "live", decision_at)
    recomputed = adjudicate_book_b(rows, policy, freeze=freeze, runtime="live").receipt
    baseline = run["strategy_adjudication"]
    if (
        baseline.get("freeze") != freeze
        or baseline.get("strategy_semantics_sha256") != recomputed.get("strategy_semantics_sha256")
        or baseline.get("baseline_codes") != recomputed.get("baseline_codes")
        or baseline.get("strategy_codes") != recomputed.get("strategy_codes")
        or baseline.get("rows") != recomputed.get("rows")
    ):
        raise ValueError("REPLAY_ACTUAL_BASELINE_MISMATCH")
    primary = selected_by_latency[args.primary_latency]
    snapshot_sha = primary["source"]["content_sha256"] if primary else None
    if args.shadow_model_output is None:
        model = {"status": "not_evaluated", "reason": "SHADOW_MODEL_OUTPUT_REQUIRED"}
        case_a = case_b = delta = None
    else:
        case_a, case_b, delta = _model_cases(
            args.shadow_model_output, freeze_sha=freeze["snapshot_sha256"],
            request_sha=request["request_sha256"], snapshot_sha=snapshot_sha,
            frozen_codes=[row["code"] for row in rows])
        model = {
            "status": "evaluated_with_independent_remote_readback",
            "output_path": str(args.shadow_model_output.resolve()),
            "output_file_sha256": hashlib.sha256(args.shadow_model_output.read_bytes()).hexdigest(),
            "execution_receipt": _json(args.shadow_model_output)["execution_receipt"],
            "baseline": case_a, "with_snapshot": case_b, "reported_delta": delta,
        }
    effects_a = _effects(case_a) if case_a else None
    effects_b = _effects(case_b) if case_b else None
    selector_replayable = effects_a == effects_b == {
        "eligible_codes": [], "wait": False, "skip_codes": [], "mode_overrides": []}
    with_snapshot = (adjudicate_book_b(rows, policy, freeze=freeze, runtime="live").receipt
                     if selector_replayable else None)
    comparison = {
        "baseline": {
            "candidate_order": [row["code"] for row in rows],
            "strategy_codes": baseline["strategy_codes"],
            "selector_rows": baseline["rows"],
            "policy_outcome": baseline["judgment"]["outcome"],
        },
        "with_primary_snapshot": {
            "snapshot_revision": primary["revision"] if primary else None,
            "snapshot_content_sha256": snapshot_sha,
            "model_output": case_b,
            "candidate_order": case_b.get("candidate_order") if case_b else None,
            "strategy_codes": with_snapshot["strategy_codes"] if with_snapshot else None,
            "selector_rows": with_snapshot["rows"] if with_snapshot else None,
            "selector_status": ("evaluated_shared_no_effect_policy" if with_snapshot
                                else "not_evaluated_requires_reviewed_policy"),
        },
        "delta": {
            "candidate_order_changed": (
                case_a.get("candidate_order") != case_b.get("candidate_order")
                if case_a and case_b else None),
            "model_action_changed": (
                case_a.get("action") != case_b.get("action") if case_a and case_b else None),
            "formal_effect_changed": effects_a != effects_b if case_a and case_b else None,
            "strategy_codes_changed": (
                baseline["strategy_codes"] != with_snapshot["strategy_codes"]
                if with_snapshot else None),
            "formal_net_effect": ("none" if selector_replayable else
                                  "not_evaluated_requires_reviewed_policy"),
        },
    }
    return {
        "schema_version": "xiaocao-morning-replay.v1", "authority": 0,
        "isolation": {
            "formal_context_written": False, "policy_published": False,
            "order_or_notification_written": False, "output_root": str(output_dir),
        },
        "bindings": {
            "trade_date": args.date, "request_path": str(args.request.resolve()),
            "request_sha256": request["request_sha256"],
            "freeze_path": str(args.freeze.resolve()), "freeze_sha256": freeze["snapshot_sha256"],
            "run_id": run["run_id"], "session": args.session,
            "recording_start": recording_start.isoformat(),
            "recording_start_basis": "CN_MP4_ONSCREEN_CLOCK_APPROXIMATE",
            "decision_at": decision_at.isoformat(),
            "clock_uncertainty_seconds": args.clock_uncertainty_seconds,
        },
        "scenarios": scenarios,
        "shadow_model": model,
        "comparison": comparison,
        "actual_execution": _actual_execution(run),
    }


def _actual_execution(run: dict) -> dict:
    final_plan = run.get("final_plan")
    plan_orders = final_plan.get("orders") if isinstance(final_plan, dict) else None
    decision_orders = ([row.get("order") for row in final_plan.get("decisions", [])]
                       if isinstance(final_plan, dict) else None)
    execution_receipts = run.get("execution_receipts")
    submissions = run.get("submission_observations")
    exact_none = (
        run.get("status") == "no_action"
        and run.get("plan_count") == 0
        and plan_orders == []
        and isinstance(decision_orders, list) and all(order is None for order in decision_orders)
        and execution_receipts == [] and submissions == []
        and run.get("order_wait") is None and run.get("persisted_plan_ids") == []
        and run.get("open_plan_reconciliations") == []
    )
    return {
        "app_status": run.get("status"), "app_reason": run.get("reason"),
        "plan_count": run.get("plan_count"),
        "final_plan_order_count": len(plan_orders) if isinstance(plan_orders, list) else None,
        "execution_receipt_count": (
            len(execution_receipts) if isinstance(execution_receipts, list) else None),
        "submission_observation_count": (
            len(submissions) if isinstance(submissions, list) else None),
        "orders_and_fills": "none_recorded" if exact_none else "unknown_or_present",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--policy-root", type=Path, default=Path("output/live/kol_policy/decisions"))
    parser.add_argument("--inbox-root", type=Path, default=DEFAULT_INBOX)
    parser.add_argument("--session", required=True)
    parser.add_argument("--recording-start", required=True)
    parser.add_argument("--latencies", type=int, nargs="+", default=[0, 30, 60])
    parser.add_argument("--primary-latency", type=int, default=30)
    parser.add_argument("--clock-uncertainty-seconds", type=float, default=3.0)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--shadow-model-output", type=Path)
    args = parser.parse_args()
    if args.primary_latency not in args.latencies:
        raise ValueError("REPLAY_PRIMARY_LATENCY_NOT_LISTED")
    value = build(args)
    value["report_sha256"] = _hash(value)
    path = _private_output(args.output_dir, args.inbox_root) / (value["report_sha256"] + ".json")
    _write(path, value)
    print(json.dumps({"path": str(path.resolve()), "report_sha256": value["report_sha256"],
                      "formal_net_effect": value["comparison"]["delta"]["formal_net_effect"]},
                     ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
