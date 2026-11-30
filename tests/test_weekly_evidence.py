from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
import pytest

from xiaocao.research.weekly_evidence import build_weekly_evidence, render_weekly_evidence, verify_snapshots

AS_OF = dt.date(2026, 9, 18)


def write(root: Path, relative: str, value, *, jsonl=False):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in value) if jsonl else json.dumps(value))
    return path


def attach_source_facts(root, row):
    identity = {field: row[field] for field in ('sample_id', 'option', 'code', 'book', 'runtime', 'day')}
    prefix = f"output/research/inputs/{row['sample_id']}_{row['option']}"
    def save(kind, fields):
        observed = row['selection_as_of'] if kind == 'decision' else row['outcome_as_of']
        path = write(root, prefix+'_'+kind+'.json', dict(schema_version=f'weekly-{kind}-facts.v1',
            observed_at=observed, **identity, **fields))
        return dict(path=path.relative_to(root).as_posix(), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    entry_price, shares = 10, 1500
    exit_price = entry_price*(1+row['gross_ret'])
    entry_gross, exit_gross = entry_price*shares, exit_price*shares
    entry_clock = row['day']+'T09:30:00+08:00'
    decision = save('decision', dict(frozen_candidates_sha256=row['frozen_candidates_sha256'],
        selected_at=row['selection_as_of'], requested_at=row['day']+'T09:24:48+08:00',
        capital_base=row['capital_base'], net_cash_flow=0, shares=shares, limit_price=10.01))
    market = save('market', dict(entry=dict(code=row['code'], observed_at=entry_clock,
        source='xiaocao_proprietary', trade_status='trading', volume=10000, low=9.98, high=10.02, vwap=entry_price),
        exit=dict(code=row['code'], observed_at=row['outcome_as_of'], source='xiaocao_proprietary',
                  trade_status='trading', volume=10000, trade=exit_price)))
    execution = save('execution', dict(decision_sha256=decision['sha256'], market_sha256=market['sha256'],
        entry=dict(code=row['code'], side='BUY', status='filled', price=entry_price, shares=shares,
            filled_at=entry_clock, observed_at=entry_clock, submitted_at=row['day']+'T09:29:57+08:00',
            fill_basis=row['fill_basis']),
        exit=dict(code=row['code'], side='SELL', status='filled', price=exit_price, shares=shares,
            filled_at=row['outcome_as_of'], observed_at=row['outcome_as_of'], fill_basis='paper_exit_proprietary_quote')))
    fees = save('fees', dict(execution_sha256=execution['sha256'], fee_basis='paper_model_rate',
        entry_fee=entry_gross*.0001, exit_fee=exit_gross*.0001, entry_fee_rate=.0001, exit_fee_rate=.0001))
    row.update(source_refs=dict(decision=decision, market=market, execution=execution, fees=fees),
        cost_ret=(entry_gross+exit_gross)*.0001/entry_gross,
        net_ret=row['gross_ret']-(entry_gross+exit_gross)*.0001/entry_gross,
        turnover=(entry_gross+exit_gross)/(2*row['capital_base']))


def comparison(root, *, bad_field=None, facts=True):
    rows = []
    days = []
    candidate_day = dt.date(2026, 8, 25)
    while len(days) < 16:
        if candidate_day.weekday() < 5:
            days.append(candidate_day)
        candidate_day += dt.timedelta(days=1)
    for i in range(16):
        day = days[i].isoformat()
        freeze = write(root, f'output/research/inputs/frozen_{i}.json', dict(day=day,
            sample_id=str(i), captured_at=day+'T09:23:00+08:00',
            candidates=[dict(code=code) for code in ('000001.XSHE', '000002.XSHE', '000003.XSHE')]))
        digest = hashlib.sha256(freeze.read_bytes()).hexdigest()
        for option, edge in [('baseline_no_kol', 0), ('current_bounded', .01), ('kol_challenger', -.01)]:
            cost = .0002
            net = .002 + edge + (i % 3) * .001 * (1 if edge > 0 else -1)
            outcome = dt.date.fromisoformat(day)+dt.timedelta(days=1)
            while outcome.weekday() >= 5:
                outcome += dt.timedelta(days=1)
            outcome_day = outcome.isoformat()
            code = {'baseline_no_kol': '000001.XSHE', 'current_bounded': '000002.XSHE',
                    'kol_challenger': '000003.XSHE'}[option]
            row = dict(sample_id=str(i), option=option, code=code, day=day, outcome_date=outcome_day,
                       selection_as_of=day+'T09:25:00+08:00', outcome_as_of=outcome_day+'T14:55:00+08:00',
                       frozen_candidates_sha256=digest,
                       frozen_candidates_path=freeze.relative_to(root).as_posix(), runtime='paper', book='B',
                       capital_base=30000, net_cash_flow=0, exposure=.5, turnover=.1,
                       decision_latency_seconds=12, execution_latency_seconds=3,
                       fill_basis='opening_window_vwap', return_basis='per_trade_net',
                       gross_ret=net+cost, cost_ret=cost, net_ret=net)
            if facts:
                attach_source_facts(root, row)
            rows.append(row)
    if bad_field:
        rows[-1].pop(bad_field)
    return write(root, 'output/research/weekly_comparison_demo.json', dict(
        schema_version=1, comparison_id='demo', return_unit='fraction', n_tried=2,
        expected_sample_ids=[str(i) for i in range(16)],
        split_declared_at='2026-08-24T12:00:00+08:00', train_end=days[7].isoformat(),
        test_start=days[8].isoformat(), rows=rows))


def test_empty_inputs_are_unknown_and_do_not_create_zero_returns(tmp_path):
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert report['status'] == 'insufficient_evidence'
    assert all(r['conclusion'] == 'insufficient_evidence' for r in report['option_comparison']['options'])
    assert all(r['mean_net_ret'] is None for r in report['option_comparison']['options'])
    assert report['paper_fill_audit']['windows']['1w']['fallback_proportion'] is None


def test_first_insight_review_binds_prior_decisions_and_market_data(tmp_path):
    ledger = 'output/live/flywheel_change_ledger.jsonl'
    market = 'output/live/daily_reconstructed.jsonl'
    write(tmp_path, ledger, [dict(date='2026-11-27', mode='PROPOSAL_ONLY')], jsonl=True)
    write(tmp_path, market, [dict(code='000852.XSHG', date='20261127', close=5982.83)], jsonl=True)
    report = build_weekly_evidence(tmp_path, as_of=dt.date(2026, 12, 4), snapshot_dir=tmp_path/'freeze')
    files = {row['path']: row for row in report['input_manifest']['files']}
    assert all(Path(files[p]['snapshot_path']).read_bytes() == (tmp_path/p).read_bytes() for p in (ledger, market))
    assert 'mode-cash' in report['strategy_insight_inventory']['open']
    assert report['mode_cash_review']['status'] == 'evidence_gap'
    assert not verify_snapshots(report)
    report['mode_cash_review']['status'] = 'observed'
    assert 'mode_cash_review_mismatch' in verify_snapshots(report)


def test_weekly_owner_freezes_new_formal_receipts_in_its_original_plan(tmp_path, monkeypatch):
    from xiaocao.research import mode_cash_guard_runs
    root = Path(__file__).resolve().parents[1]
    registration = Path('docs/research/2026-11-30-mode-cash.json')
    (tmp_path/registration).parent.mkdir(parents=True)
    (tmp_path/registration).write_bytes((root/registration).read_bytes())
    pair = 'output/research/runs/mode-cash-forward-2027-01-29/pair.json'
    raw = b'{"date":"2027-01-29","test":"receipt from guard producer"}'
    calls = []
    def prepare(project, as_of, workpaper, trial):
        calls.append((project, as_of.isoformat(), workpaper['as_of'], trial['decision_date']))
        return {pair: raw}

    monkeypatch.setattr(mode_cash_guard_runs, 'prepare', prepare)
    date = dt.date(2027, 1, 29)
    build_weekly_evidence(tmp_path, as_of=date)
    assert not calls
    report = build_weekly_evidence(tmp_path, as_of=date, snapshot_dir=tmp_path/'freeze', prepare_mode_cash_runs=True)
    assert calls == [(tmp_path, '2027-01-29', '2027-01-29', '2027-01-29')]
    entry = next(r for r in report['input_manifest']['files'] if r['path'] == pair)
    assert Path(entry['snapshot_path']).read_bytes() == raw
    assert pair not in report['input_manifest']['missing_patterns'] and not verify_snapshots(report)


def test_weekly_captures_referred_app_simulation_owner_and_its_pause(tmp_path):
    day = '2026-12-04'
    decision = dict(thesis='观察原单', disposition='refer_app_review', referred_at=day,
                    handoff=dict(app_owner='native Book B', max_assignments=2))
    write(tmp_path, 'output/live/flywheel_change_ledger.jsonl', [
        dict(date=day, strategy_insights=dict(authority=0, as_of=day, items={'example': decision})),
        dict(date='2026-12-18', strategy_insights=dict(authority=0, as_of='2026-12-18',
                                                      items={'future': decision})),
    ], jsonl=True)
    base = 'output/live/book_b_live_execution/strategy_pilots/'
    for key in ('example', 'future', 'unrelated'):
        write(tmp_path, base+key+'/authorization.json', dict(date=day))
        write(tmp_path, base+key+'/assignments/001.json', dict(day='2026-12-08'))
        (tmp_path/(base+key+'/pause')).write_text('暂停新增分配')
    report = build_weekly_evidence(tmp_path, as_of=dt.date(2026, 12, 11), snapshot_dir=tmp_path/'freeze')
    files = {row['path']: row for row in report['input_manifest']['files'] if row['path'].startswith(base)}
    assert set(files) == {base+'example/'+p for p in ('authorization.json','assignments/001.json','pause')}
    assert Path(files[base+'example/pause']['snapshot_path']).read_text() == '暂停新增分配'


def test_snapshot_replays_source_after_original_changes_and_detects_tampering(tmp_path):
    comparison(tmp_path)
    snapshot = tmp_path / 'audit'
    report = build_weekly_evidence(tmp_path, as_of=AS_OF, snapshot_dir=snapshot)
    source = tmp_path / 'output/research/weekly_comparison_demo.json'
    source.write_text('{}')
    assert verify_snapshots(report) == []
    item = next(r for r in report['input_manifest']['files'] if 'weekly_comparison' in r['path'])
    Path(item['snapshot_path']).write_text('{}')
    assert verify_snapshots(report)


def test_low_open_review_freezes_decisions_and_reports_missing_alerts_from_registration(tmp_path):
    journal = 'output/live/decision_journal.jsonl'
    alerts = 'output/live/alerts.jsonl'
    source = write(tmp_path, journal, [dict(ts='2026-11-30T09:46:38+08:00')], jsonl=True)
    prior = build_weekly_evidence(tmp_path, as_of=dt.date(2026, 11, 27))['input_manifest']
    assert journal not in {r['path'] for r in prior['files']}
    assert alerts not in prior['missing_patterns']

    date = dt.date(2026, 12, 4)
    snapshot = tmp_path / 'snapshots'
    first = build_weekly_evidence(tmp_path, as_of=date, snapshot_dir=snapshot)
    assert alerts in first['input_manifest']['missing_patterns']
    write(tmp_path, alerts, [dict(book='B', alert='SELL_TRIGGERED')], jsonl=True)
    report = build_weekly_evidence(tmp_path, as_of=date, snapshot_dir=snapshot)
    frozen = {item['path']: item for item in report['input_manifest']['files']}
    for name in (journal, alerts):
        assert Path(frozen[name]['snapshot_path']).read_bytes() == (tmp_path / name).read_bytes()
    source.write_text('')
    assert verify_snapshots(report) == []


def test_three_options_produce_verified_support_rejection_and_cost_time_metrics(tmp_path):
    comparison(tmp_path)
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    group = report['option_comparison']['comparisons'][0]
    options = {r['option']: r for r in group['options']}
    assert options['current_bounded']['conclusion'] == 'supported'
    assert options['kol_challenger']['conclusion'] == 'rejected'
    assert options['current_bounded']['guard_result']['walk_forward']['test_days'] == 8
    assert .0002 < options['current_bounded']['mean_cost_ret'] < .000202
    assert options['current_bounded']['mean_decision_latency_seconds'] == 12
    assert report['promotion']['auto_promote'] is False


def test_incomplete_or_future_selected_cohort_cannot_be_called_supported(tmp_path):
    path = comparison(tmp_path, bad_field='cost_ret')
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert report['option_comparison']['comparisons'][0]['conclusion'] == 'insufficient_evidence'
    data = json.loads(path.read_text())
    data['rows'][-1]['cost_ret'] = .0002
    data['rows'][-1]['selection_as_of'] = '2026-09-17T09:25:00+08:00'
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert 'selection_after_signal_day' in report['option_comparison']['comparisons'][0]['missing_evidence']


def test_proxy_fill_audit_counts_unique_entries_and_excludes_unknown(tmp_path):
    rows = [dict(book='B', code=str(i), entry_date='2026-09-15', shares=100, entry_price=10,
                 entry_price_basis=basis) for i, basis in enumerate([
                     'opening_window_vwap', 'limit_fallback', 'retry_realtime_after_limit_reject', None])]
    write(tmp_path, 'output/live/positions.jsonl', rows, jsonl=True)
    # Duplicate BUY represents same entry and must not double its count.
    write(tmp_path, 'output/live/paper_trades.jsonl', [dict(book='B', code='0', date='2026-09-15',
          side='BUY', shares=100, price=10, price_basis='opening_window_vwap')], jsonl=True)
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    audit = report['paper_fill_audit']['windows']['1w']
    assert audit['entry_count'] == 4
    assert audit['fallback_count'] == 1
    assert audit['proxy_count'] == 2
    assert audit['unknown_count'] == 1
    assert audit['confirmed_window_count'] == 0
    assert audit['reported_window_count'] == 1
    assert audit['excluded_from_confirmed_count'] == 4
    rendered = '\n'.join(render_weekly_evidence(report))
    assert '记录窗口标签 1（原窗口待证）' in rendered
    assert '窗口证据 1' not in rendered
    assert audit['fallback_proportion'] == .25


def test_historical_rejection_preserved_but_no_artifacts_means_unverified(tmp_path):
    write(tmp_path, 'kronos_screen/HYPOTHESES.jsonl', [dict(id='XH-1', ts='2026-09-01T12:00:00',
        verdict='REJECTED', metrics=dict(n_days=40, test_edge=-.1)),
        dict(id='XH-1', ts='2026-09-20T12:00:00', verdict='PASS')], jsonl=True)
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    row = report['hypotheses'][0]
    assert row['recorded_verdict'] == 'REJECTED'
    assert row['conclusion'] == 'insufficient_evidence'
    assert row['scope'] == 'historical_verdict_not_this_week'
    assert row['metrics']['test_edge'] == -.1


def test_manifest_hash_mismatch_cannot_launder_pass(tmp_path):
    write(tmp_path, 'output/research/runs/demo/trades.jsonl', [dict(day='2026-09-01', strat_ret=.1, base_ret=0)], jsonl=True)
    write(tmp_path, 'output/research/runs/demo/verdict.json', dict(verdict='PASS'))
    write(tmp_path, 'output/research/runs/demo/manifest.json', dict(created_at='2026-09-16T12:00:00',
        hypothesis_id='XH-1', protocol_id='shortline-book-b-v1',
        inputs=dict(trades_sha256='0'*64, n_rows=1),
        artifacts=dict(trades='trades.jsonl', verdict='verdict.json'),
        parameters=dict(n_tried=2, cache_only=True, min_days=8), verdict=dict(status='PASS')))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert 'trades_checksum_mismatch' in report['research_runs'][0]['missing_evidence']
    assert report['research_runs'][0]['conclusion'] == 'insufficient_evidence'


def test_self_reported_freeze_hash_and_label_contaminated_selection_are_insufficient(tmp_path):
    path = comparison(tmp_path)
    data = json.loads(path.read_text())
    data['rows'][-1]['frozen_candidates_sha256'] = 'b'*64
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert 'frozen_candidate_original_missing_or_checksum_mismatch' in report['option_comparison']['comparisons'][0]['missing_evidence']
    freeze_path = tmp_path / data['rows'][-1]['frozen_candidates_path']
    freeze = json.loads(freeze_path.read_text())
    freeze['candidates'][0]['executable_net_ret'] = .9
    freeze_path.write_text(json.dumps(freeze))
    for row in data['rows'][-3:]:
        row['frozen_candidates_sha256'] = hashlib.sha256(freeze_path.read_bytes()).hexdigest()
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert 'outcome_fields_in_selection_freeze' in report['option_comparison']['comparisons'][0]['missing_evidence']


def test_native_statement_nested_valuation_is_retained_and_undated_is_explicit(tmp_path):
    write(tmp_path, 'output/live/book_b_live_execution/accounting_reports/daily.json', dict(
        valuation_status='dated_observation', journal=dict(journal_head_sha256='a'*64),
        valuation=dict(observed_at='2026-09-18T15:10:00+08:00', journal_head_sha256='a'*64,
                       status='unclassified_cash', cumulative_pnl=None, fee_basis='estimated_plan_rate',
                       marked_nav='31000.00', net_contributed_capital='30000.00')))
    write(tmp_path, 'output/live/book_b_live_execution/accounting_reports/missing.json', dict(valuation=None))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert len(report['accounting_observations']) == 1
    observed = report['accounting_observations'][0]
    assert observed['valuation']['marked_nav'] == '31000.00'
    assert observed['valuation']['cumulative_pnl'] is None
    assert observed['profit_attribution'] == 'not_established'
    assert any('accounting_report_undated' in missing for missing in report['missing_evidence'])


def test_self_reported_comparison_without_fact_originals_is_insufficient(tmp_path):
    comparison(tmp_path, facts=False)
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    group = report['option_comparison']['comparisons'][0]
    assert group['conclusion'] == 'insufficient_evidence'
    assert all(row['conclusion'] == 'insufficient_evidence' for row in group['options'])
    assert 'decision_original_missing_or_checksum_mismatch' in group['missing_evidence']


@pytest.mark.parametrize('kind,field,value,expected', [
    ('decision', 'code', '000099.XSHE', 'decision_source_identity_mismatch'),
    ('execution', 'entry.price', 10.5, 'source_paper_fill_price_mismatch'),
    ('market', 'entry.observed_at', '2026-09-20T09:30:00+08:00', 'source_fill_market_identity_or_clock_unproven'),
    ('fees', 'entry_fee', 20, 'source_fee_rate_amount_mismatch'),
    ('fees', 'observed_at', '2026-09-20T14:55:00+08:00', 'fees_source_observation_clock_unproven'),
    ('decision', 'selected_at', '2026-09-16T09:25:00', 'source_fact_economics_or_clocks_incomplete'),
    ('market', 'entry.vwap', float('nan'), 'source_opening_window_or_limit_unproven'),
])
def test_rebound_source_hash_cannot_hide_wrong_identity_fill_future_quote_or_fee(tmp_path, kind, field, value, expected):
    path = comparison(tmp_path)
    data = json.loads(path.read_text())
    row = data['rows'][-1]
    ref = row['source_refs'][kind]
    source_path = tmp_path / ref['path']
    source = json.loads(source_path.read_text())
    target = source
    parts = field.split('.')
    for key in parts[:-1]:
        target = target[key]
    target[parts[-1]] = value
    source_path.write_text(json.dumps(source))
    ref['sha256'] = hashlib.sha256(source_path.read_bytes()).hexdigest()
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    group = report['option_comparison']['comparisons'][0]
    assert group['conclusion'] == 'insufficient_evidence'
    assert expected in group['missing_evidence']


def test_missing_or_tampered_actual_source_and_membership_cannot_pass(tmp_path):
    path = comparison(tmp_path)
    data = json.loads(path.read_text())
    row = data['rows'][-1]
    market_path = tmp_path / row['source_refs']['market']['path']
    market_path.write_text('{}')
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert 'market_original_missing_or_checksum_mismatch' in report['option_comparison']['comparisons'][0]['missing_evidence']
    market_path.unlink()
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert report['option_comparison']['comparisons'][0]['conclusion'] == 'insufficient_evidence'
    # Restore sources, then change selection membership with a self-consistent freeze digest.
    attach_source_facts(tmp_path, row)
    freeze_path = tmp_path / row['frozen_candidates_path']
    freeze = json.loads(freeze_path.read_text())
    freeze['candidates'] = [dict(code='000999.XSHE')]
    freeze_path.write_text(json.dumps(freeze))
    for option in data['rows'][-3:]:
        option['frozen_candidates_sha256'] = hashlib.sha256(freeze_path.read_bytes()).hexdigest()
        attach_source_facts(tmp_path, option)
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert 'decision_code_not_in_frozen_candidates' in report['option_comparison']['comparisons'][0]['missing_evidence']


def test_naive_comparison_clocks_are_observations_without_point_in_time_authority(tmp_path):
    path = comparison(tmp_path)
    data = json.loads(path.read_text())
    data['rows'][-1]['selection_as_of'] = '2026-09-16T09:25:00'
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    assert 'point_in_time_clocks_missing' in report['option_comparison']['comparisons'][0]['missing_evidence']
    assert report['option_comparison']['comparisons'][0]['conclusion'] == 'insufficient_evidence'


@pytest.mark.parametrize('bad_path', [None, [], {}])
def test_malformed_original_path_returns_insufficient_instead_of_crashing(tmp_path, bad_path):
    path = comparison(tmp_path)
    data = json.loads(path.read_text())
    data['rows'][-1]['source_refs']['execution']['path'] = bad_path
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    group = report['option_comparison']['comparisons'][0]
    assert group['conclusion'] == 'insufficient_evidence'
    assert 'execution_original_missing_or_checksum_mismatch' in group['missing_evidence']
    assert 'independent_fact_originals_required' in group['missing_evidence']


@pytest.mark.parametrize('bad_refs', [None, [], 7])
def test_non_mapping_source_refs_returns_insufficient(tmp_path, bad_refs):
    path = comparison(tmp_path)
    data = json.loads(path.read_text())
    data['rows'][-1]['source_refs'] = bad_refs
    path.write_text(json.dumps(data))
    report = build_weekly_evidence(tmp_path, as_of=AS_OF)
    group = report['option_comparison']['comparisons'][0]
    assert group['conclusion'] == 'insufficient_evidence'
    assert 'decision_original_missing_or_checksum_mismatch' in group['missing_evidence']


def test_frozen_morning_inputs_include_prior_session_conflicts_and_only_local_bound_responses(tmp_path):
    live = Path('output/live')
    store = live / 'morning_sources/normalized'
    day, prior = '2026-11-30', '2026-11-27'
    write(tmp_path, live/'book_t_v2_trading_calendar.json',
          {'source': 'p-xcapi', 'as_of': day, 'open_dates': [prior, day]})

    def response(day, kind, codes):
        raw = json.dumps(codes).encode()
        digest = hashlib.sha256(raw).hexdigest()
        local = store / (digest + '.json')
        path = tmp_path / local
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {'requested_date': day, 'source': kind, 'response_sha256': digest,
                'response_path': str(local), 'status': 'populated'}

    pool = response(day, 'pool:dixi', ['000001.XSHE'])
    rank1 = response(day, 'sort:38', ['000001.XSHE', '600000.XSHG'])
    rank2 = response(day, 'sort:38', ['600000.XSHG', '000001.XSHE'])
    # A producer path from the original checkout still resolves only against the observed root.
    rank2['response_path'] = '/original/checkout/' + rank2['response_path']
    previous = response(prior, 'sort:38', ['301000.XSHE'])
    unrelated = response(day, 'stock_index', ['300001.XSHE'])
    bad = response(day, 'pool:jieli', ['000002.XSHE'])
    bad['response_path'] = '/foreign/' + Path(bad['response_path']).name
    link = response(day, 'pool:qibao', ['000003.XSHE'])
    link_path = tmp_path / link['response_path']
    outside = tmp_path / 'elsewhere'
    link_path.rename(outside)
    link_path.symlink_to(outside)
    corrupt = response(day, 'pool:jieli', ['000004.XSHE'])
    (tmp_path / corrupt['response_path']).write_text('["000005.XSHE"]')
    daily = {'trade_date': day, 'sources': [pool, rank1, rank2, unrelated, bad, link, corrupt]}
    ready_path = live/f'recommend_source_readiness_{day}.json'
    write(tmp_path, ready_path, daily)
    write(tmp_path, live/f'recommend_source_readiness_{prior}.json', {'trade_date': prior, 'sources': [previous]})
    for other in ('2026-11-26', '2026-12-01'):
        write(tmp_path, live/f'recommend_source_readiness_{other}.json', {'trade_date': other, 'sources': []})
    checkpoint = write(tmp_path, live/'morning_bundles'/day/('a'*64)/'checkpoint.json',
                       {'capture': {'source_readiness': daily}})
    commit = write(tmp_path, live/f'morning_bundle_commit_{day}.json',
                   {'checkpoint_path': str(checkpoint), 'checkpoint_sha256': hashlib.sha256(checkpoint.read_bytes()).hexdigest()})

    report = build_weekly_evidence(tmp_path, as_of=dt.date.fromisoformat(day), snapshot_dir=tmp_path/'snap')
    items = {r['path']: r for r in report['input_manifest']['files']}
    for path in (ready_path, checkpoint.relative_to(tmp_path), commit.relative_to(tmp_path)):
        assert items[str(path)]['status'] == 'captured'
    for row in (rank1, rank2, previous, pool):
        item = items[str(store / (row['response_sha256'] + '.json'))]
        assert item['status'] == 'captured' and item['sha256'] == row['response_sha256']
    assert items[corrupt['response_path']]['status'] == 'invalid'
    for row in (unrelated, bad, link):
        assert str(store / (row['response_sha256'] + '.json')) not in items
    assert all('2026-12-01' not in p and '2026-11-26' not in p for p in items)
    write(tmp_path, live/'book_t_v2_trading_calendar.json',
          {'source': 'p-xcapi', 'as_of': day, 'open_dates': [day]})
    sparse = build_weekly_evidence(tmp_path, as_of=dt.date.fromisoformat(day))
    assert previous['response_path'] in {r['path'] for r in sparse['input_manifest']['files']}
    (tmp_path / pool['response_path']).write_text('[]')
    assert not verify_snapshots(report)
    old = build_weekly_evidence(tmp_path, as_of=dt.date.fromisoformat(prior))
    assert not any(str(store) in r['path'] for r in old['input_manifest']['files'])
