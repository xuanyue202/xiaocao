"""Production compact-review and bounded-HTTP seams, without network credentials."""
import copy
import json
from pathlib import Path

import pytest
import requests

from tests.test_kol_opening_preparation import case, NOW, save  # noqa: F401
from tests.test_kol_prepared_policy import prepared_packet
from xiaocao.kol.decision_review_packet import build
from xiaocao.kol.prepared_policy import materialize
from xiaocao.kol.household import LiangHuiMcpClient
from xiaocao.kol.trading_context import ReadOnlyPublicationTransport, TradingContextError
from xiaocao.kol.publication import canonical_sha256
from xiaocao.kol import opening_preparation as prep


def test_review_input_preserves_all_cited_bodies_semantics_and_unknowns_without_archive(case):
    # Large irrelevant longitudinal payload must remain in the original context,
    # while every eligible viewpoint and cited full body remains reviewable.
    case['context']['viewpoints'] = [{'record_id':'archive', 'text':'old '*10000}]
    prepared, packet, request = prepared_packet(case)
    decision = materialize(prepared, packet, request, now=NOW.replace(minute=26))['decision']
    original = copy.deepcopy(prepared)
    value = build(prepared, packet, request, decision)
    assert value['authority'] == 0 and value['status'] == 'independent_review_required'
    assert value['decision'] == decision and value['decision_sha256']
    assert value['cited_reports'][0]['report_body'] == prepared['context']['reports'][0]['report_body']
    assert value['eligible_source_projection']['active_viewpoints']
    assert value['prepared_conclusions']['implications'] == packet['implications']
    assert value['preparation_conditions']['request_conditions'] == prepared['draft']['policy_template']['request_conditions']
    assert value['preparation_coverage'] == prepared['draft']['coverage']
    assert value['known_unresolved_conditions'] == prepared['draft']['policy_template']['unresolved_semantic_conditions']
    assert value['archive_counts']['viewpoints'] == 1
    assert 'old old' not in json.dumps(value)
    assert value['context_sha256'] == prepared['context']['context_sha256']
    assert value['review_input_sha256'] == canonical_sha256({k:v for k,v in value.items() if k!='review_input_sha256'})
    assert prepared == original


def test_review_input_preserves_exact_account_date_and_session_conditions(case):
    conditions = [dict(field='account_risk_status', op='eq', value='NORMAL', evidence_ref='risk-check'),
                  dict(field='trade_date', op='eq', value='2026-10-23', evidence_ref='dated-source'),
                  dict(field='session_phase', op='eq', value='opening_auction', evidence_ref='phase-check')]
    prepared, packet, request = prepared_packet(case, template_updates={'request_conditions':conditions})
    decision = materialize(prepared, packet, request, now=NOW.replace(minute=26))['decision']
    value = build(prepared, packet, request, decision)
    assert value['preparation_conditions']['request_conditions'] == conditions
    assert value['preparation_conditions']['valid_until'] == prepared['draft']['valid_until']
    all_ids = {i['id'] for i in value['prepared_conclusions']['implications']+value['other_prepared_implications']}
    assert all_ids == {i['id'] for i in prepared['draft']['implications']}


@pytest.mark.parametrize('damage', ['source_missing', 'source_changed', 'request', 'preparation'])
def test_compact_review_cannot_detach_from_source_or_decision(case, damage):
    prepared, packet, request = prepared_packet(case)
    decision = materialize(prepared, packet, request, now=NOW.replace(minute=26))['decision']
    if damage == 'source_missing': prepared['context']['reports'] = []
    elif damage == 'source_changed': decision['source_refs'][0]['content_sha256'] = 'f'*64
    elif damage == 'request': request['request_sha256'] = 'f'*64
    else: packet['preparation_sha256'] = 'f'*64
    with pytest.raises(ValueError, match='KOL_REVIEW_PACKET'): build(prepared, packet, request, decision)


def test_dispatch_provides_hash_bound_review_input_and_retains_full_publication_context(case):
    from xiaocao.live.morning_dispatch import write_warm_dispatch
    from xiaocao.live.kol_policy import decision_sha256
    prepared, packet, request = prepared_packet(case)
    path = save(case['root']/'packet.json', packet)
    request.pop('request_sha256')
    request['kol_inputs'] = dict(packet_path=str(path), packet_sha256=packet['packet_sha256'],
                                 warm_worker=prepared['worker_id'])
    request['request_sha256'] = decision_sha256(request)
    dispatch = prep.read_json(write_warm_dispatch(request, case['root']/'request.json', now=NOW.replace(minute=26)))
    candidate = prep.read_json(Path(dispatch['prepared_policy_path']))
    review = prep.read_json(Path(candidate['review_input_path']))
    context = prep.read_json(Path(candidate['context_path']))
    assert review['review_input_sha256'] == candidate['review_input_sha256']
    assert review['decision_sha256'] == candidate['decision_sha256']
    assert context == prepared['context'] and review['context_sha256'] == context['context_sha256']


def test_trading_transport_zero_retry_is_one_http_attempt_with_remaining_socket_budget(monkeypatch):
    attempts = []
    def timeout(request, *, timeout):
        attempts.append(timeout)
        raise requests.exceptions.Timeout('fixture-only')
    client = LiangHuiMcpClient('https://fixture.invalid/mcp', {'X-Fixture':'not-a-secret'}, opener=timeout)
    transport = ReadOnlyPublicationTransport(client, timeout_seconds=10, retries=0,
        max_read_calls=10, total_timeout_seconds=.1)
    monkeypatch.setattr('xiaocao.kol.household.time.sleep', lambda _: pytest.fail('No inner retry/backoff'))
    with pytest.raises(TradingContextError):
        transport.call_tool('get_kol_record', {'kind':'report','record_id':'fixture'})
    assert len(attempts) == 1 and 0 < attempts[0] <= .1


def test_generic_client_retains_its_existing_source_writer_retry_policy(monkeypatch):
    attempts, backoffs = [], []
    def timeout(request, *, timeout):
        attempts.append(timeout)
        raise requests.exceptions.Timeout('fixture-only')
    client = LiangHuiMcpClient('https://fixture.invalid/mcp', {'X-Fixture':'not-a-secret'}, opener=timeout)
    monkeypatch.setattr('xiaocao.kol.household.time.sleep', backoffs.append)
    with pytest.raises(ValueError): client.call_tool('get_kol_record', {'kind':'report','record_id':'fixture'})
    assert attempts == [30]*5 and backoffs == [.5,1.,1.5,2.]
