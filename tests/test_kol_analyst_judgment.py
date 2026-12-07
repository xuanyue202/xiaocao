"""Qualitative sources can drive reviewed decisions, never numeric source orders."""
from dataclasses import replace

import pytest

from xiaocao.kol.analyst_judgment import effects_sha256, validate_judgment, verify_sources
from xiaocao.live import kol_policy
from tests.test_kol_policy import selection_decision, NOW, CODE, OTHER
from tests.test_kol_opening_preparation import case  # noqa: F401


def judgment(effects, report_id='report-1', quote='连续退潮有修复预期，重点看低位赚钱效应'):
    assessments = {axis: {
        'judgment': text, 'source_claim_ids': ['repair'], 'evidence_refs': ['fixture:current-frozen-facts']}
        for axis, text in {
            'attention': 'Prioritize low-position repair candidates under existing eligibility.',
            'comparison': 'Prefer the eligible alternative with demonstrated absorption to the baseline.',
            'sizing': 'A small probe is justified; choose our cap from the account risk budget.',
            'waiting': 'Wait only for the stated missing condition, not a teacher allocation number.',
            'exit': 'Exit the owned holding if current evidence contradicts the repair thesis.'}.items()}
    assessments['waiting']['reconsider_when'] = ['Reassess when current absorption evidence changes.']
    return {'schema_version': 'kol-analyst-judgment.v1',
            'source_claims': [{'id': 'repair', 'source_report_id': report_id, 'source_quote': quote}],
            'assessments': assessments,
            'sizing': {'owner': 'analyst', 'buy_scale': effects['buy_scale'],
                       'risk_budget_basis': 'Use 10% of the original 50% batch ceiling; account risk may tighten it.'},
            'uncertainties': [], 'effects_sha256': effects_sha256(effects)}


@pytest.mark.app_simulation
def test_qualitative_judgment_changes_candidate_actual_shares_wait_and_exit(tmp_path):
    from tests.test_kol_selection import row
    from tests.test_book_b_live_policy import _risk
    from xiaocao.live.book_b_allocation import BookBAllocationFacts, allocate_policy_rows
    decision, review, binding = selection_decision()
    decision.update(buy_scale=.1, exit_codes=[CODE])
    decision['analyst_judgment'] = judgment(decision)
    review.update(analyst_judgment_reviewed=True, decision_sha256=kol_policy.decision_sha256(decision))
    kol_policy.publish_decision(tmp_path, decision, review, NOW)
    snapshot = kol_policy.load_decision(tmp_path, 'B', 'live', NOW)
    assert kol_policy.describe_judgment(snapshot)['analyst_judgment'] == decision['analyst_judgment']
    rows = [{**row(code, 'A', rank), 'date': '2026-09-06', 'open': 10., 'basket_price': 10.1}
            for code, rank in [(CODE, 1), (OTHER, 4)]]
    selected, receipt = kol_policy.select_book_b(rows, snapshot, freeze=binding)
    assert receipt['baseline_codes'] == [CODE] and receipt['selected_codes'] == [OTHER]
    candidates = [r for r in selected if r['mode_exec_star']]
    allocation = BookBAllocationFacts(settled_nav=30000, available_cash=30000)
    risk = _risk(NOW)
    _, baseline = allocate_policy_rows(candidates, allocation, {'status': 'neutral'}, risk)
    _, trial = allocate_policy_rows(candidates, allocation, snapshot, risk)
    assert 0 < trial['rows_by_code'][OTHER]['mode_exec_planned_shares'] < baseline['rows_by_code'][OTHER]['mode_exec_planned_shares']
    # These are caps on the same original budget, not successive multipliers.
    _, tighter = allocate_policy_rows(candidates, allocation, snapshot, replace(risk, deploy_factor=.08))
    assert tighter['by_code'][OTHER]['effective_deploy_factor'] == .08
    assert kol_policy.exit_adjustment(snapshot, CODE)['triggered'] is True
    assert kol_policy.exit_adjustment(snapshot, OTHER)['triggered'] is False
    decision.update(decision_id='wait', buy_scale=0)
    decision['analyst_judgment'] = judgment(decision)
    review['decision_sha256'] = kol_policy.decision_sha256(decision)
    kol_policy.publish_decision(tmp_path, decision, review, NOW)
    wait = kol_policy.load_decision(tmp_path, 'B', 'live', NOW)
    _, waiting = allocate_policy_rows(candidates, allocation, wait, risk)
    assert waiting['rows_by_code'] == {}
    assert wait['record']['decision']['analyst_judgment']['assessments']['waiting']['reconsider_when']


@pytest.mark.parametrize('damage', ['self_size', 'effect_changed', 'missing_axis', 'unattributed', 'no_budget', 'review', 'material'])
def test_judgment_cannot_be_unreviewed_unattributed_or_detached_from_effects(tmp_path, damage):
    decision, review, _ = selection_decision()
    decision['analyst_judgment'] = value = judgment(decision)
    review['analyst_judgment_reviewed'] = True
    if damage == 'self_size': value['sizing']['owner'] = 'teacher'
    elif damage == 'effect_changed': decision['buy_scale'] = .2
    elif damage == 'missing_axis': value['assessments'].pop('attention')
    elif damage == 'unattributed': value['assessments']['exit']['source_claim_ids'] = []
    elif damage == 'no_budget': value['sizing']['risk_budget_basis'] = ''
    elif damage == 'review': review['analyst_judgment_reviewed'] = False
    else:
        value['uncertainties'] = [{'condition': 'Absorption not proved', 'affected_axes': ['sizing'],
                                  'disposition': 'blocks_effect', 'reason': 'Material to this wait decision.'}]
    review['decision_sha256'] = kol_policy.decision_sha256(decision)
    with pytest.raises(ValueError, match='ANALYST_JUDGMENT'):
        kol_policy.publish_decision(tmp_path, decision, review, NOW)


def test_every_preserved_unknown_needs_an_explicit_disposition():
    effects = {'buy_scale': .1}
    value = judgment(effects)
    with pytest.raises(ValueError, match='COVERAGE_MISMATCH'):
        validate_judgment(value, effects, report_ids={'report-1'}, unresolved=['unresolved condition'])
    verify_sources(value, {'report-1': {'report_body': value['source_claims'][0]['source_quote']}})
    with pytest.raises(ValueError, match='SOURCE_QUOTE_UNPROVEN'):
        verify_sources(value, {'report-1': {'report_body': 'different source'}})


@pytest.mark.parametrize('disposition,axis,works', [('background', 'sizing', True),
                                                   ('blocks_effect', 'exit', True),
                                                   ('blocks_effect', 'sizing', False)])
def test_prepared_unknowns_block_only_reviewed_affected_effects(case, disposition, axis, works):
    from tests.test_kol_prepared_policy import prepared_packet
    from xiaocao.kol.prepared_policy import materialize
    from tests.test_kol_opening_preparation import NOW as PREP_NOW
    effects = {'buy_scale': .1, 'skip_codes': [], 'exit_codes': []}
    value = judgment(effects, 'r', 'source')
    value['uncertainties'] = [{'condition': 'A separate macro thesis remains unquantified',
                             'affected_axes': [axis], 'disposition': disposition,
                             'reason': 'Independently checked whether this condition affects the selected effect.'}]
    case['review']['analyst_judgment_reviewed'] = True
    prepared, packet, facts = prepared_packet(case, template_updates={**effects, 'analyst_judgment': value,
        'unresolved_semantic_conditions': [value['uncertainties'][0]['condition']]})
    if works:
        result = materialize(prepared, packet, facts, now=PREP_NOW.replace(minute=26))
        assert result['decision']['buy_scale'] == .1
        assert result['decision']['analyst_judgment']['uncertainties'] == value['uncertainties']
        assert result['review'] == 'not_performed'
    else:
        with pytest.raises(ValueError, match='SEMANTIC_REVIEW_NEEDED'):
            materialize(prepared, packet, facts, now=PREP_NOW.replace(minute=26))


def test_preparation_requires_independent_judgment_review_and_exact_source(case):
    from tests.test_kol_prepared_policy import prepared_packet
    effects = {'buy_scale': .1}
    with pytest.raises(ValueError, match='ANALYST_REVIEW_REQUIRED'):
        prepared_packet(case, template_updates={**effects, 'analyst_judgment': judgment(effects, 'r', 'source')})


def test_publication_checks_judgment_quote_against_current_report(tmp_path, bundle):
    from tests.test_kol_trading_decision import publish
    decision, review, context, _ = bundle
    report_id = context['reports'][0]['report_id']
    decision['analyst_judgment'] = judgment(decision, report_id, 'invented words')
    review.update(analyst_judgment_reviewed=True, decision_sha256=kol_policy.decision_sha256(decision))
    with pytest.raises(ValueError):
        publish(tmp_path, bundle)
    decision['analyst_judgment'] = judgment(decision, report_id, '完整报告及反证。')
    review['decision_sha256'] = kol_policy.decision_sha256(decision)
    assert publish(tmp_path, bundle)['status'] == 'published'


# Same fixture exercises the real publisher's current manifest/source path.
from tests.test_kol_trading_decision import bundle  # noqa: E402,F401
