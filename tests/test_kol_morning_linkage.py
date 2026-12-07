"""Same source brief, pre-freeze readiness and distinct APP/Paper request ownership."""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest

from tests.test_kol_opening_preparation import case, NOW, save  # noqa: F401
from tests.test_kol_rolling_preparation import source, current_input  # noqa: F401
from tests.test_kol_consumer_acceptance import analyst_source, publication_source  # noqa: F401
from xiaocao.kol import opening_preparation as prep
from xiaocao.kol.preparation_adoption import adoption
from xiaocao.live.kol_policy import decision_sha256
from xiaocao.live.morning_dispatch import write_warm_dispatch


def paper_binding(root, monkeypatch):
    binding = dict(trade_date='2026-10-23', automation_id='xiaocao-daily-morning-execution',
                   owner_thread_id='paper-owner', run_id='original-paper')
    run = root/'output/live/auto/runs/original-paper'
    save(run/'manifest.json', dict(market_date=binding['trade_date'], run_id=binding['run_id'],
         automation_id=binding['automation_id'], thread_id=binding['owner_thread_id']))
    monkeypatch.setenv('CODEX_AUTOMATION_ID', binding['automation_id'])
    monkeypatch.setenv('CODEX_THREAD_ID', binding['owner_thread_id'])
    monkeypatch.setenv('XIAOCAO_DAILY_RUN_DIR', str(run))
    return binding


def test_paper_0910_cli_checks_shared_preparation_before_freeze_without_model(source, monkeypatch, capsys):
    from scripts import kol_current_review as cli
    from xiaocao.kol import trading_context as tc
    from xiaocao.live import current_review
    binding = paper_binding(source['root'], monkeypatch)
    current_path = current_input(source, binding, as_of=NOW)
    def cache_only(**kwargs):
        assert kwargs['read_report_ids'] == [] and kwargs['include_report_bodies'] is False
        return {}
    monkeypatch.setattr(tc, 'build_trading_context', cache_only)
    monkeypatch.setattr(tc, 'write_trading_projection', lambda *a, **kw: prep.read_json(current_path)['projection'])
    monkeypatch.setattr(current_review, 'prepare', lambda *a, **kw: pytest.fail('No preloaded current worker'))
    class Clock:
        @classmethod
        def now(cls, tz): return NOW.astimezone(tz)
    monkeypatch.setattr(cli, 'datetime', Clock)
    monkeypatch.setattr(sys, 'argv', ['kol_current_review.py', 'paper-prepare', '--root', str(source['root'])])
    assert cli.main() == 0
    value = json.loads(capsys.readouterr().out)
    assert value['status'] == 'ready_for_fact_checks' and value['warmup_path'] is None
    assert value['preparation_path'] == str(source['prepared_path'])
    assert prep.read_json(Path(value['input_path']))['binding'] == binding


def test_same_shared_source_produces_distinct_runtime_requests_without_peer_dependency(publication_source, monkeypatch):
    from xiaocao.live import current_review
    source, _ = publication_source
    prepared = analyst_source(source)
    source_path = source['root']/'analyst-prepared.json'
    before = source_path.read_bytes()
    monkeypatch.setattr(current_review, 'deliver', lambda *a, **kw: pytest.fail('No current worker'))
    outputs, publication_events = [], []
    now = NOW.replace(minute=25, second=40)
    freeze = dict(market_date='2026-10-23', strategy_run_id='one-producer', strategy_sha='a'*40,
        snapshot_sha256='b'*64, snapshot_raw_sha256='c'*64, snapshot_row_count=0, checkpoint_sha256='d'*64)
    for runtime in ('live','paper'):
        if runtime == 'paper': binding = paper_binding(source['root'], monkeypatch)
        else:
            binding = dict(trade_date='2026-10-23', automation_id='xiaocao-book-b-live-morning',
                           owner_thread_id='app-owner', runner_pid=os.getpid())
            monkeypatch.setenv('CODEX_AUTOMATION_ID', binding['automation_id'])
            monkeypatch.setenv('CODEX_THREAD_ID', binding['owner_thread_id'])
        ip = current_input(source, binding, as_of=now)
        adopted = adoption(source_path, ip, now=now, judgment_mode='conditional_first_v2')
        ap = save(ip.parent/(runtime+'-adoption.json'), adopted)
        facts = dict(book='B', runtime=runtime, binding=binding, trade_date='2026-10-23',
            requested_at=now.isoformat(), review_wait_until='2026-10-23T09:27:30+08:00',
            entry_deadline='2026-10-23T11:30:00+08:00', max_wait_seconds=110,
            judgment_mode='conditional_first_v2', freeze=freeze, freeze_sha256=freeze['snapshot_sha256'],
            strategy_sha=freeze['strategy_sha'], candidates=[], account_risk={'status':'NORMAL','deploy_factor':1})
        packet = prep.opening_packet(source_path, ip, facts, now=now, adoption_path=ap)
        pp = save(ip.parent/(runtime+'-packet.json'), packet)
        facts['kol_inputs'] = dict(packet_path=str(pp), packet_sha256=packet['packet_sha256'], warm_worker=None)
        facts['request_sha256'] = decision_sha256(facts)
        rp = save(ip.parent/(runtime+'-request.json'), facts)
        dp = write_warm_dispatch(facts, rp, now=now)
        dispatch = prep.read_json(dp)
        assert dispatch['next_action'] == 'independently_review_prepared_draft', dispatch.get('deferred_overlay', {}).get('reason')
        candidate = prep.read_json(Path(dispatch['prepared_policy_path']))
        decision = prep.read_json(Path(candidate['decision_path']))
        assert decision['runtime'] == runtime and decision['morning_request_sha256'] == facts['request_sha256']
        assert packet['preparation_sha256'] == prepared['preparation_sha256']
        outputs.append(decision)
        publication_events.append(dict(request_path=str(rp), dispatch_path=str(dp)))
    assert outputs[0]['morning_request_sha256'] != outputs[1]['morning_request_sha256']
    assert outputs[0]['selection_binding'] == outputs[1]['selection_binding'] == freeze
    # Concurrent independent publications share the formal store/lock, not the
    # review or account. Each source-reader fixture has its own read accounting.
    from tests.test_kol_consumer_acceptance import publish_handoff
    from tests.test_kol_trading_decision import Reader
    from xiaocao.live.kol_policy import load_decision
    def publish(event):
        return publish_handoff(event, root=source['root'], reader=Reader(), clock=lambda:now, stats={})
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(publish, publication_events))
    assert all(r['status']=='published' for r in receipts)
    for decision in outputs:
        snapshot = load_decision(source['root']/'output/live/kol_policy/decisions', 'B', decision['runtime'], now)
        assert snapshot['status'] == 'validated'
        assert snapshot['record']['decision']['morning_request_sha256'] == decision['morning_request_sha256']
    assert source_path.read_bytes() == before
