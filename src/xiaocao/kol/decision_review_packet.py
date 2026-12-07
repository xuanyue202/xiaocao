"""Compact independent current review; full publication evidence stays separate."""
from __future__ import annotations

import copy

from .publication import canonical_sha256
from .opening_preparation import read_projection
from .trading_decision import _source
from xiaocao.live.kol_policy import decision_sha256


def build(prepared: dict, packet: dict, request: dict, decision: dict) -> dict:
    """Consume already validated immutable inputs; retain all eligible semantics."""
    context = prepared['context']
    if (packet['preparation_sha256'] != prepared['preparation_sha256']
            or decision['morning_request_sha256'] != request['request_sha256']):
        raise ValueError('KOL_REVIEW_PACKET_BINDING_INVALID')
    reports = {r['report_id']: r for r in context['reports']}
    template = prepared['draft'].get('policy_template') or {}
    current_implications = {i['id'] for i in packet.get('implications', [])}
    cited = []
    for reference in decision['source_refs']:
        row = reports.get(reference['report_id'])
        if row is None or _source(row) != reference or not isinstance(row.get('report_body'), str):
            raise ValueError('KOL_REVIEW_PACKET_CITED_SOURCE_INVALID')
        cited.append({'source_ref': reference, 'author': row.get('author'),
                      'manifest_sha256': row.get('manifest_sha256'), 'report_body': row['report_body']})
    value = {'schema_version': 'kol-current-review-input.v1', 'authority': 0,
        'status': 'independent_review_required',
        'request_sha256': request['request_sha256'], 'decision_sha256': decision_sha256(decision),
        'context_sha256': context['context_sha256'], 'preparation_sha256': prepared['preparation_sha256'],
        'packet_sha256': packet['packet_sha256'], 'decision': decision,
        'current_request': {k:v for k,v in request.items() if k not in {'kol_inputs', 'dispatch_budget'}},
        'eligible_source_projection': read_projection(prepared['projection']),
        'prepared_conclusions': {k:packet.get(k) for k in (
            'implications', 'synthesis', 'invalidated_implications', 'invalidated_synthesis',
            'source_coverage_limits', 'followup_conditions', 'delta')},
        'preparation_conditions': {
            'request_conditions': template.get('request_conditions', []),
            'prepared_at': prepared['draft']['prepared_at'],
            'valid_until': prepared['draft']['valid_until'], 'accepted_at': prepared['accepted_at']},
        'preparation_coverage': prepared['draft']['coverage'],
        'other_prepared_implications': [i for i in prepared['draft']['implications']
                                        if i['id'] not in current_implications],
        'known_unresolved_conditions': prepared['draft'].get('policy_template', {}).get(
            'unresolved_semantic_conditions', []),
        'cited_reports': cited, 'source_coverage': context.get('coverage'),
        'attribution_note': 'Published report bodies mix attributed quotations, paraphrases and publisher analysis. '
            'A report excerpt is not automatically a verbatim teacher statement; independently check its level.',
        'coverage_note': 'Prepared narrative coverage limits retain their original dated scope. '
            'Machine source_coverage/archive_counts describe this bound context. Report any inconsistency; '
            'do not silently reconcile it or claim complete remote discovery.',
        'acknowledge_unloaded_report_ids': context.get('unloaded_report_ids', []),
        'archive_counts': {k: len(context.get(k, [])) for k in (
            'report_index', 'viewpoints', 'evaluations', 'relations')},
        'instruction': 'Review current applicability, attribution, conditions and risk independently. '
            'All eligible published semantics and cited full bodies are included; unchanged historical '
            'extraction was already independently prepared. Full context remains required by the publisher. '
            'This input and prior review flags are not approval or current trading authority.'}
    detached = copy.deepcopy(value)
    return {**detached, 'review_input_sha256': canonical_sha256(detached)}
