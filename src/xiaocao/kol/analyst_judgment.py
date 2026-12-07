"""Validate attributed qualitative reasoning bound to existing executable effects.

Numbers belong to the analyst's risk judgment, never an inferred teacher order.
This module verifies structure; independent review verifies semantic relevance.
"""
from __future__ import annotations

from .publication import canonical_sha256
from .selection import SelectionError

AXES = {'attention', 'comparison', 'sizing', 'waiting', 'exit'}
EFFECT_FIELDS = ('buy_scale', 'skip_codes', 'exit_codes', 'xiaocao_mode_overrides',
                 'mode_mappings', 'selection_preferences')


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise SelectionError('ANALYST_JUDGMENT_' + reason)


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def effects_sha256(effects: dict) -> str:
    return canonical_sha256({key: effects.get(key, [] if key != 'buy_scale' else 1)
                             for key in EFFECT_FIELDS})


def validate_judgment(judgment: dict, effects: dict, *, report_ids: set[str],
                      unresolved: list[str] | None = None) -> None:
    _require(isinstance(judgment, dict) and set(judgment) == {
        'schema_version', 'source_claims', 'assessments', 'sizing',
        'uncertainties', 'effects_sha256'}, 'FIELDS_INVALID')
    _require(judgment['schema_version'] == 'kol-analyst-judgment.v1', 'SCHEMA_INVALID')
    _require(judgment['effects_sha256'] == effects_sha256(effects), 'EFFECTS_MISMATCH')
    claims = judgment['source_claims']
    _require(isinstance(claims, list) and bool(claims), 'SOURCES_REQUIRED')
    ids = set()
    for claim in claims:
        _require(isinstance(claim, dict) and set(claim) == {'id', 'source_report_id', 'source_quote'},
                 'SOURCE_FIELDS_INVALID')
        _require(_text(claim['id']) and claim['id'] not in ids
                 and claim['source_report_id'] in report_ids and _text(claim['source_quote']),
                 'SOURCE_INVALID')
        ids.add(claim['id'])
    assessments = judgment['assessments']
    _require(isinstance(assessments, dict) and set(assessments) == AXES, 'FIVE_ASSESSMENTS_REQUIRED')
    for axis, assessment in assessments.items():
        fields = {'judgment', 'source_claim_ids', 'evidence_refs'}
        if axis == 'waiting':
            fields.add('reconsider_when')
        _require(isinstance(assessment, dict) and set(assessment) == fields
                 and _text(assessment['judgment']), 'ASSESSMENT_INVALID')
        refs = assessment['source_claim_ids']
        _require(isinstance(refs, list) and bool(refs) and all(_text(ref) and ref in ids for ref in refs),
                 'ASSESSMENT_SOURCE_REQUIRED')
        evidence = assessment['evidence_refs']
        _require(isinstance(evidence, list) and bool(evidence) and all(map(_text, evidence)),
                 'CURRENT_EVIDENCE_REQUIRED')
        if axis == 'waiting':
            reasons = assessment['reconsider_when']
            _require(isinstance(reasons, list) and bool(reasons) and all(map(_text, reasons)),
                     'RECONSIDERATION_REQUIRED')
    sizing = judgment['sizing']
    _require(isinstance(sizing, dict) and set(sizing) == {'owner', 'buy_scale', 'risk_budget_basis'}
             and sizing['owner'] == 'analyst' and type(sizing['buy_scale']) in (int, float)
             and 0 <= sizing['buy_scale'] <= 1 and sizing['buy_scale'] == effects['buy_scale']
             and _text(sizing['risk_budget_basis']), 'RISK_BUDGET_REQUIRED')
    uncertainties = judgment['uncertainties']
    _require(isinstance(uncertainties, list), 'UNCERTAINTIES_REQUIRED')
    conditions = []
    for item in uncertainties:
        _require(isinstance(item, dict) and set(item) == {
            'condition', 'affected_axes', 'disposition', 'reason'}, 'UNCERTAINTY_INVALID')
        _require(_text(item['condition']) and item['condition'] not in conditions
                 and _text(item['reason']) and item['disposition'] in {'background', 'blocks_effect'},
                 'UNCERTAINTY_DISPOSITION_REQUIRED')
        axes = item['affected_axes']
        _require(isinstance(axes, list) and bool(axes) and all(_text(a) and a in AXES for a in axes),
                 'UNCERTAINTY_SCOPE_REQUIRED')
        conditions.append(item['condition'])
    if unresolved is not None:
        _require(conditions == unresolved, 'UNRESOLVED_COVERAGE_MISMATCH')


def blocking_conditions(judgment: dict, effects: dict) -> list[str]:
    """Only pre-reviewed background exclusions can avoid the legacy global gate."""
    active = set()
    if effects.get('selection_preferences') or effects.get('xiaocao_mode_overrides'):
        active.update({'attention', 'comparison'})
    if effects['buy_scale'] != 1 or effects['skip_codes']:
        active.update({'sizing', 'waiting'})
    if effects['exit_codes']:
        active.add('exit')
    return [item['condition'] for item in judgment['uncertainties']
            if item['disposition'] == 'blocks_effect' and active.intersection(item['affected_axes'])]


def verify_sources(judgment: dict, reports: dict[str, dict]) -> None:
    for claim in judgment['source_claims']:
        _require(claim['source_quote'] in reports.get(claim['source_report_id'], {}).get('report_body', ''),
                 'SOURCE_QUOTE_UNPROVEN')
