"""Read-only exit context for explicitly registered, already filled user probes.

This grants no entry authority and never changes a morning freeze or BUY intent.
The only exit profile is the existing Book B v5 profile; broker/T+1 gates remain.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def _read(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("EXPERIMENT_MONITOR_SYMLINK")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("EXPERIMENT_MONITOR_OBJECT_REQUIRED")
    return value


def load_experimental_context(freeze_dir: Path, lot) -> dict | None:
    from .book_b_live_morning import _plan_intent_path, read_durable_live_plan_intent
    from .book_b_accounting import replay_owned
    from .trading_execution import ExecutionStore, ExecutionState

    root = Path(freeze_dir) / "book_b_live_execution"
    key = hashlib.sha256(lot.owned_lot_id.encode()).hexdigest()
    path = root / "experimental_monitor_contexts" / (key + ".json")
    if not path.exists():
        return None
    capsule = _read(path)
    plan = read_durable_live_plan_intent(_read(_plan_intent_path(root, lot.owned_lot_id)))
    decision_path = Path(plan.snapshot_ref)
    decision = _read(decision_path)
    proof = hashlib.sha256(json.dumps(
        decision, ensure_ascii=False, sort_keys=True, default=str,
    ).encode()).hexdigest()
    receipt = ExecutionStore(root / "events.jsonl").current(plan.plan_id)
    owned = replay_owned(root).lots.get(plan.plan_id)
    if not (
        capsule.get("schema_version") == "user-experiment-monitor.v1"
        and capsule.get("plan_id") == plan.plan_id == lot.owned_lot_id
        and capsule.get("plan_hash") == plan.plan_hash
        and capsule.get("decision_raw_sha256") == hashlib.sha256(decision_path.read_bytes()).hexdigest()
        and capsule.get("exit_profile") == "v5"
        and plan.price_rule == "user_authorized_one_off_low_position_repair_probe"
        and plan.side == "BUY" and plan.book == "B" and plan.environment == "live"
        and plan.logical_account_id == "primary"
        and plan.code == lot.code == decision.get("code")
        and plan.trade_date == lot.entry_date
        and plan.snapshot_ref == lot.snapshot_ref
        and plan.allocation_proof_hash == proof
        and decision.get("strategy_kind") == "explicit_user_directed_one_off_exploration"
        and decision.get("source_verified_kol_policy") is False
        and decision.get("shares") == plan.shares == 100
        and decision.get("limit_price") == plan.limit_price
        and decision.get("max_notional") == plan.notional <= 2000
        and receipt is not None and receipt.state == ExecutionState.FILLED
        and receipt.plan_hash == plan.plan_hash and receipt.submit_claim_id
        and receipt.broker_order_id == capsule.get("broker_order_id")
        and not receipt.submit_chain_uncertain and not receipt.cancel_chain_uncertain
        and receipt.filled_shares == plan.shares and receipt.remaining_shares == 0
        and receipt.locator_proof.get("fill_aggregate_proven") is True
        and owned is not None and owned["shares"] == lot.shares > 0
        and owned["snapshot_ref"] == plan.snapshot_ref
    ):
        raise ValueError("EXPERIMENT_MONITOR_BINDING_UNPROVEN")
    return {"profile": "v5", "mode": "用户授权低位修复探索"}
