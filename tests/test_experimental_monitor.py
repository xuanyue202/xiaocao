"""Experimental exit context; APP regressions use the legal test window."""
import hashlib
import json
from types import SimpleNamespace
import pytest
from xiaocao.live.experimental_monitor import load_experimental_context
from xiaocao.live.trading_execution import ExecutionState
pytestmark = pytest.mark.app_simulation


def test_unregistered_lot_keeps_original_source_validation(tmp_path):
    assert load_experimental_context(tmp_path, SimpleNamespace(owned_lot_id='ordinary')) is None


@pytest.mark.parametrize('fault', [None, 'plan_hash', 'decision', 'uncertain', 'shares'])
def test_context_requires_original_intent_and_owned_fill(tmp_path, monkeypatch, fault):
    from xiaocao.live import book_b_live_morning, book_b_accounting, trading_execution
    root = tmp_path / 'book_b_live_execution'
    plan_id = 'book-b:2026-10-23:000001.XSHE:BUY:user-explore-01'
    source = tmp_path / 'decision.json'
    decision = dict(code='000001.XSHE', shares=100, limit_price=2.2, max_notional=220,
                    source_verified_kol_policy=False,
                    strategy_kind='explicit_user_directed_one_off_exploration')
    source.write_text(json.dumps(decision))
    proof = hashlib.sha256(json.dumps(decision, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    plan = SimpleNamespace(plan_id=plan_id, plan_hash='bound', snapshot_ref=str(source),
        allocation_proof_hash=proof, price_rule='user_authorized_one_off_low_position_repair_probe',
        side='BUY', book='B', environment='live', logical_account_id='primary', code='000001.XSHE',
        trade_date='2026-10-23', shares=100, limit_price=2.2, notional=220)
    intent = book_b_live_morning._plan_intent_path(root, plan_id)
    intent.parent.mkdir(parents=True)
    intent.write_text('{}')
    monkeypatch.setattr(book_b_live_morning, 'read_durable_live_plan_intent', lambda _: plan)
    receipt = SimpleNamespace(state=ExecutionState.FILLED, plan_hash='bound', submit_claim_id='claim',
        broker_order_id='9000001', submit_chain_uncertain=fault == 'uncertain', cancel_chain_uncertain=False,
        filled_shares=100, remaining_shares=0, locator_proof={'fill_aggregate_proven': True})
    monkeypatch.setattr(trading_execution.ExecutionStore, 'current', lambda *_: receipt)
    owned = {plan_id: dict(shares=99 if fault == 'shares' else 100, snapshot_ref=str(source))}
    monkeypatch.setattr(book_b_accounting, 'replay_owned', lambda _: SimpleNamespace(lots=owned))
    capsule = dict(schema_version='user-experiment-monitor.v1', plan_id=plan_id,
        plan_hash='wrong' if fault == 'plan_hash' else 'bound', exit_profile='v5',
        broker_order_id='9000001', decision_raw_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    path = root / 'experimental_monitor_contexts' / (hashlib.sha256(plan_id.encode()).hexdigest() + '.json')
    path.parent.mkdir()
    path.write_text(json.dumps(capsule))
    if fault == 'decision':
        source.write_text(json.dumps({**decision, 'shares': 200}))
    lot = SimpleNamespace(owned_lot_id=plan_id, code=plan.code, entry_date=plan.trade_date,
                         snapshot_ref=str(source), shares=100)
    if fault:
        with pytest.raises(ValueError, match='EXPERIMENT_MONITOR_BINDING_UNPROVEN'):
            load_experimental_context(tmp_path, lot)
    else:
        assert load_experimental_context(tmp_path, lot) == {'profile': 'v5', 'mode': '用户授权低位修复探索'}
