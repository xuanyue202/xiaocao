"""Consumer paths for qualitative decisions; isolated sources, no APP/network effects."""
import copy
import os
import time
from datetime import timedelta
from pathlib import Path

import pytest

from tests.test_kol_opening_preparation import case, save, NOW  # noqa: F401
from tests.test_kol_rolling_preparation import source  # noqa: F401
from tests.test_kol_analyst_judgment import judgment
from tests.test_kol_prepared_policy import prepared_packet
from tests.test_kol_selection import row
from xiaocao.kol import opening_preparation as prep, rolling_preparation as rolling
from xiaocao.kol.selection_preview import preview
from xiaocao.live.morning_dispatch import write_warm_dispatch
from xiaocao.live import kol_policy


def analyst_source(source, *, scale=1, disposition='background', conditions=None):
    draft = copy.deepcopy(source['draft'])
    report = source['context']['reports'][0]
    report_id, quote = report['report_id'], report['report_body']
    template = dict(buy_scale=scale, skip_codes=[], exit_codes=[], rationale='Analyst current judgment.',
        invalidation_conditions=['Reassess changed facts.'], xiaocao_mode_overrides=[], mode_mappings=[],
        source_report_ids=[report_id], request_conditions=conditions or [],
        unresolved_semantic_conditions=['Unquantified macro background'])
    value = judgment({**template, 'selection_preferences': draft['selection_preferences']}, report_id, quote)
    if scale in (0, 1):
        value['sizing']['risk_budget_basis'] = ('Retain cash until the missing condition is reassessed.' if scale==0
            else 'No additional cap justified; retain the original account/batch budget and risk limits.')
    value['uncertainties'] = [dict(condition=template['unresolved_semantic_conditions'][0],
        affected_axes=['comparison'], disposition=disposition,
        reason='Independent review checked whether the macro thesis affects current comparison.')]
    draft['policy_template'] = {**template, 'analyst_judgment': value}
    review = {**source['review'], 'draft_sha256': prep.canonical_sha256(draft),
              'policy_template_reviewed': True, 'analyst_judgment_reviewed': True}
    prepared = prep.accept_preparation(source['path'], draft, review, source['dispatch'], source['context'],
                                       now=prep.aware(source['value']['accepted_at'])+timedelta(seconds=1))
    path = save(source['root']/'analyst-prepared.json', prepared)
    rolling.register(source['path'], path, prepared)
    return prepared


@pytest.mark.parametrize('disposition,expected', [('background', 'prepared_preview'),
                                                ('blocks_effect', 'baseline')])
def test_producer_uses_same_effect_scoped_unknowns_as_trading_consumers(source, disposition, expected):
    prepared = analyst_source(source, disposition=disposition)
    rows = [{**row('000001.XSHE', 'A', 1), 'date': '2026-10-23'},
            {**row('000002.XSHE', 'B', 4), 'date': '2026-10-23'}]
    before = copy.deepcopy(rows)
    result = preview(rows, {'market_date': '2026-10-23', 'snapshot_sha256': 'a'*64},
        root=source['root'], now=NOW, fingerprint_reader=lambda *a: prepared['source_fingerprint'])
    assert result['status'] == expected
    assert result['selected_codes'][0] == ('000002.XSHE' if expected == 'prepared_preview' else '000001.XSHE')
    assert result['authority'] == 0 and result['policy_adoption'] == 'not_performed' and rows == before
    assert result['unresolved_semantic_conditions'] == ['Unquantified macro background']


def test_producer_cannot_apply_selection_when_template_needs_unobserved_account_fact(source):
    prepared = analyst_source(source, conditions=[dict(field='account_risk_status', op='eq',
        value='NORMAL', evidence_ref='account risk must be verified by its consumer')])
    rows = [{**row('000001.XSHE', 'A', 1), 'date': '2026-10-23'},
            {**row('000002.XSHE', 'B', 4), 'date': '2026-10-23'}]
    result = preview(rows, {'market_date': '2026-10-23', 'snapshot_sha256': 'a'*64},
        root=source['root'], now=NOW, fingerprint_reader=lambda *a: prepared['source_fingerprint'])
    assert result['status'] == 'baseline' and result['selected_codes'] == ['000001.XSHE']


def test_analyst_dispatch_validates_bound_semantics_once_and_does_not_launch_model(case, monkeypatch):
    from xiaocao.kol import prepared_policy
    from xiaocao.live import current_review
    case['review']['analyst_judgment_reviewed'] = True
    prepared, packet, facts = prepared_packet(case, template_updates={
        'buy_scale': .1, 'analyst_judgment': judgment({'buy_scale': .1}, 'r', 'source')})
    packet_path = save(case['root']/'packet.json', packet)
    facts.pop('request_sha256')
    facts['kol_inputs'] = dict(packet_path=str(packet_path), packet_sha256=packet['packet_sha256'],
                              warm_worker=prepared['worker_id'])
    facts['request_sha256'] = kol_policy.decision_sha256(facts)
    calls = []
    bound = prepared_policy._bound_template
    def count(*args, **kwargs):
        calls.append(1)
        return bound(*args, **kwargs)
    monkeypatch.setattr(prepared_policy, '_bound_template', count)
    monkeypatch.setattr(current_review, 'deliver', lambda *a, **k: pytest.fail('No current model'))
    path = write_warm_dispatch(facts, case['root']/'request.json', now=NOW.replace(minute=26))
    assert prep.read_json(path)['next_action'] == 'independently_review_prepared_draft'
    assert len(calls) == 1


@pytest.fixture
def publication_source(source):
    """Real publication validator envelopes, read through an in-memory transport."""
    from tests.test_kol_trading_decision import Reader, register
    from tests.test_kol_rolling_preparation import EARLY
    from xiaocao.kol import trading_context
    from xiaocao.runner_recovery import _hash
    reader = Reader()
    register(source['root'], reader)
    context = trading_context.build_trading_context(repo_root=source['root'], client=reader,
        clock=lambda: EARLY-timedelta(minutes=1))
    report = context['reports'][0]
    for row in source['projection']['active_viewpoints']:
        row.update(report_id=report['report_id'], report_content_sha256=report['content_sha256'])
    projection = source['projection']
    projection['projection_sha256'] = prep.canonical_sha256({k:v for k,v in projection.items() if k!='projection_sha256'})
    summary = dict(projection_path=str(save(source['root']/'manifest-projection.json', projection)),
                   projection_sha256=projection['projection_sha256'])
    source['inputs'] = rolling.input_payload(summary, binding=source['inputs']['binding'], repo_root=source['root'])
    save(source['path'], source['inputs'])
    source['draft']['input_sha256'] = _hash(source['inputs'])
    for preference in source['draft']['selection_preferences']:
        preference.update(source_report_id=report['report_id'], source_quote=report['report_body'])
    source['context'] = context
    source['dispatch']['input_sha256'] = _hash(source['inputs'])
    source['review'].update(context_sha256=context['context_sha256'],
                           dispatch_sha256=prep.canonical_sha256(source['dispatch']))
    reader.calls.clear()
    return source, reader


def publish_handoff(event, *, root, reader, clock, stats):
    from tests.test_kol_trading_decision import review_for
    from xiaocao.kol.trading_decision import publish_trading_decision
    handoff = prep.read_json(Path(event['dispatch_path']))
    assert handoff['next_action'] == 'independently_review_prepared_draft', handoff
    candidate = prep.read_json(Path(handoff['prepared_policy_path']))
    decision = prep.read_json(Path(candidate['decision_path']))
    context = prep.read_json(Path(candidate['context_path']))
    request = prep.read_json(Path(event['request_path']))
    # Fixture independent reviewer: this exercises publication, not model quality
    # or human review latency. No production review or source is written.
    review = review_for(decision, context)
    review.update(morning_request_sha256=request['request_sha256'], mode_mapping_reviewed=True,
                  selection_preferences_reviewed=True, analyst_judgment_reviewed=True)
    started = time.perf_counter()
    receipt = publish_trading_decision(root, decision, review, context, client=reader,
                                      clock=clock, morning_request=request)
    stats['publication_ms'] = (time.perf_counter()-started)*1000
    calls = len(reader.calls)
    assert publish_trading_decision(root, decision, review, context, client=reader,
        clock=clock, morning_request=request) == receipt
    assert len(reader.calls) == calls == 1  # One cited head; no full archive reads.
    stats['source_head_calls'] = calls
    return receipt


@pytest.mark.app_simulation
@pytest.mark.parametrize('runtime', ['live', 'paper'])
@pytest.mark.parametrize('scale,source_failure,neutral', [
    (0, False, False), (.1, False, False), (1, False, False), (.1, True, False), (1, False, True)])
def test_actual_consumer_entry_to_publication_selection_and_allocation(
        publication_source, monkeypatch, record_property, runtime, scale, source_failure, neutral):
    from tests.test_kol_rolling_preparation import current_input
    from xiaocao.kol.preparation_adoption import adoption
    from xiaocao.live import current_review, paper_morning_kol
    from xiaocao.live.book_b_workflow import adjudicate_book_b
    from xiaocao.live.book_b_allocation import BookBAllocationFacts, allocate_policy_rows, allocate_frozen_rows
    from xiaocao.live.paper_decision_support import apply_buy_policy
    from tests.test_book_b_live_policy import _risk, _morning_cli
    source, reader = publication_source
    if neutral:
        source['draft']['selection_preferences'] = []
    analyst_source(source, scale=scale)
    now = NOW.replace(minute=25, second=40)
    automation = 'xiaocao-book-b-live-morning' if runtime=='live' else 'xiaocao-daily-morning-execution'
    binding = dict(automation_id=automation, owner_thread_id='consumer-'+runtime, trade_date='2026-10-23')
    if runtime == 'live': binding['runner_pid'] = os.getpid()
    else:
        binding['run_id'] = 'original-paper'
        save(source['root']/'output/live/auto/runs/original-paper/manifest.json', dict(
            market_date=binding['trade_date'], automation_id=automation, thread_id=binding['owner_thread_id'],
            run_id=binding['run_id']))
    monkeypatch.setenv('CODEX_AUTOMATION_ID', automation)
    monkeypatch.setenv('CODEX_THREAD_ID', binding['owner_thread_id'])
    monkeypatch.setattr(current_review, 'deliver', lambda *a, **k: pytest.fail('No golden-window model'))
    current_path = current_input(source, binding, as_of=now)
    rows = [{**row(code, 'A', rank), 'date': binding['trade_date'], 'open': 10., 'basket_price': 10.1}
            for code, rank in [('000001.XSHE', 1), ('000002.XSHE', 4)]]
    # The prepared mode-B preference promotes the reserve alternative.
    rows[1]['mode'] = 'B'
    freeze = dict(market_date=binding['trade_date'], strategy_run_id='original', strategy_sha='c'*40,
        snapshot_sha256='a'*64, snapshot_raw_sha256='b'*64, snapshot_row_count=2, checkpoint_sha256='d'*64)
    stats = {'runtime': runtime, 'scale': scale, 'source_failure': source_failure, 'neutral': neutral,
             'model_calls': 0, 'sleep_calls': 0}
    def emit(event):
        from xiaocao.kol.trading_decision import TradingDecisionError
        reader.fail = source_failure
        started = time.perf_counter()
        try:
            publish_handoff(event, root=source['root'], reader=reader, clock=lambda:now, stats=stats)
        except TradingDecisionError:
            assert source_failure
            stats['publication_ms'] = (time.perf_counter()-started)*1000
            stats['source_head_calls'] = len(reader.calls)
    started = time.perf_counter()
    if runtime == 'live':
        cli = _morning_cli(monkeypatch)
        monkeypatch.setenv('CODEX_THREAD_ID', binding['owner_thread_id'])
        request = dict(book='B', runtime='live', trade_date=binding['trade_date'], binding=binding,
            candidates=rows, freeze=freeze, freeze_sha256=freeze['snapshot_sha256'], strategy_sha=freeze['strategy_sha'],
            freeze_path=str(source['root']/'freeze.jsonl'),
            policy_root=str(source['root']/'output/live/kol_policy/decisions'), account_risk={'status':'NORMAL','deploy_factor':1},
            requested_at=now.isoformat(), entry_deadline='2026-10-23T11:30:00+08:00', max_wait_seconds=120.,
            review_wait_until='2026-10-23T09:27:30+08:00', judgment_mode='conditional_first_v2')
        adopted = adoption(source['root']/'analyst-prepared.json', current_path, now=now,
                           judgment_mode=request['judgment_mode'])
        adopted_path = save(current_path.parent/'adopted.json', adopted)
        packet = prep.opening_packet(source['root']/'analyst-prepared.json', current_path, request,
                                      now=now, adoption_path=adopted_path)
        packet_path = save(current_path.parent/'packet.json', packet)
        request['kol_inputs'] = dict(packet_path=str(packet_path), packet_sha256=packet['packet_sha256'], warm_worker=None)
        monkeypatch.setattr(cli, '_emit_json', emit)
        support = cli._review_rendezvous(request, now=lambda:now,
            sleep=lambda _: pytest.fail('Ready policy must not sleep'), monotonic=time.monotonic)
    else:
        monkeypatch.setattr(paper_morning_kol, 'build_trading_context', lambda **kw: {})
        monkeypatch.setattr(paper_morning_kol, 'write_trading_projection', lambda *a, **kw:
                            prep.read_json(current_path)['projection'])
        monkeypatch.setattr(paper_morning_kol, 'read_consumed_rows', lambda *a, **kw: rows)
        review = paper_morning_kol.PaperKolReview(source['root'], current_path.parent, binding['trade_date'], freeze,
            now=lambda:now, preview=lambda *a, **kw: ({'authority':'preview_only'}, {'deploy_factor':1}), emit=emit)
        assert review.tick()
        support = review.receipt
    stats['entry_to_published_ms'] = (time.perf_counter()-started)*1000
    assert support['status'] == ('deferred' if source_failure else 'validated'), support
    if source_failure:
        assert support['reason'] == 'KOL_CURRENT_PUBLICATION_FAILED'
        assert support['support_outcome']['request_sha256'] == support['request_sha256']
        assert not list((source['root']/'output/live/kol_policy/decisions').glob('*.json'))
    policy = kol_policy.load_decision(source['root']/'output/live/kol_policy/decisions', 'B', runtime, now)
    started = time.perf_counter()
    adjudication = adjudicate_book_b(rows, policy, freeze=freeze, runtime=runtime, support_receipt=support)
    expected = 'deferred' if source_failure else 'completed_no_change' if neutral else 'completed_changed'
    assert adjudication.receipt['support_attempt']['outcome'] == expected
    selected = [r for r in adjudication.rows if r['mode_exec_star']]
    assert selected[0]['code'] == ('000001.XSHE' if source_failure or neutral else '000002.XSHE')
    facts = BookBAllocationFacts(settled_nav=60000, available_cash=60000)
    if runtime == 'live':
        _, allocation = allocate_policy_rows(selected, facts, policy, _risk(now, 60000))
        final = list(allocation['rows_by_code'].values())
    else:
        baseline = allocate_frozen_rows(selected, facts)
        for item in baseline: item['execution_price'] = 10.
        final, _ = apply_buy_policy(baseline, policy, {'deploy_factor':1,'status':'NORMAL','receipt_sha256':'e'*64},
                                   kill_factor=1, fee_rate=.0001)
    stats['adjudicate_and_allocate_ms'] = (time.perf_counter()-started)*1000
    shares = sum(r['mode_exec_planned_shares'] for r in final)
    assert (shares == 0) if scale==0 and not source_failure else (shares > 0)
    if scale==.1 and not source_failure: assert shares < 300
    stats['allocated_shares'] = shares
    stats['fixture_independent_review_latency_measured'] = False
    record_property('consumer_measurement', __import__('json').dumps(stats))


def test_slow_source_is_bounded_by_original_publication_budget(tmp_path, record_property):
    import threading
    from tests.test_kol_trading_decision import Reader, register, review_for, NOW as BASE_NOW
    from tests.test_kol_policy import make_decision
    from xiaocao.kol import trading_decision as td, trading_context as tc
    now = BASE_NOW.replace(hour=1, minute=26)  # 09:26 Shanghai, before the support cutoff.
    reader = Reader()
    register(tmp_path, reader)
    context = tc.build_trading_context(repo_root=tmp_path, client=reader, clock=lambda:now)
    decision = make_decision(as_of=now)
    decision['source_refs'] = [td._source(row) for row in context['reports']]
    request = dict(book='B', runtime='live', trade_date=now.date().isoformat(),
        requested_at=now.isoformat(), judgment_mode='conditional_first_v2', max_wait_seconds=.05,
        entry_deadline=(now+timedelta(seconds=.05)).isoformat(),
        review_wait_until=(now+timedelta(seconds=.05)).isoformat())
    request['request_sha256'] = kol_policy.decision_sha256(request)
    decision.update(morning_request_sha256=request['request_sha256'], mode_mappings=[])
    decision['analyst_judgment'] = judgment(decision, context['reports'][0]['report_id'], '完整报告及反证。')
    review = review_for(decision, context)
    review.update(analyst_judgment_reviewed=True, morning_request_sha256=request['request_sha256'],
                  mode_mapping_reviewed=True)
    release, called = threading.Event(), threading.Event()
    original = reader.call_tool
    def stalled(*args):
        called.set()
        release.wait(1)
        return original(*args)
    reader.call_tool = stalled
    started = time.perf_counter()
    try:
        with pytest.raises(td.TradingDecisionError):
            td.publish_trading_decision(tmp_path, decision, review, context, client=reader,
                clock=lambda:now, morning_request=request)
        elapsed = time.perf_counter()-started
        assert called.is_set() and not release.is_set()  # Prove the source call was actually reached.
        assert elapsed < .5  # Must not wait for the one-second stalled transport.
        assert not list((tmp_path/td.POLICY_PATH/'decisions').glob('*.json'))
        record_property('source_timeout_measurement', __import__('json').dumps(
            {'budget_ms':50, 'elapsed_ms':elapsed*1000, 'published':False}))
    finally:
        release.set()  # Release this fixture's read-only daemon; no background business writes.
