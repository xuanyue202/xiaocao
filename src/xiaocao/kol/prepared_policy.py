"""Instantiate already reviewed conditional semantics, returning an unapproved draft.

No semantic classification, review approval, policy-store write or execution.
New evidence/unresolved prose defers conditional-first requests; legacy workers
retain their original bounded branch.
"""
from __future__ import annotations

import copy
import math
from pathlib import Path
from datetime import date, datetime, timezone
from time import perf_counter

from .publication import canonical_sha256
from .selection import conditions_hold, SelectionError
from xiaocao.live import kol_policy

_EFFECT_FIELDS = {'buy_scale','skip_codes','exit_codes','rationale','invalidation_conditions',
                  'xiaocao_mode_overrides','mode_mappings'}
_TEMPLATE_FIELDS = _EFFECT_FIELDS | {'source_report_ids','request_conditions','unresolved_semantic_conditions'}
_FACT_FIELDS = {'account_risk_status', 'account_deploy_factor', 'session_phase', 'trade_date'}


def unresolved_effects(template: dict, preferences: list[dict]) -> list[str]:
    judgment = template.get('analyst_judgment')
    if judgment is None:
        return template['unresolved_semantic_conditions']
    from .analyst_judgment import blocking_conditions
    return blocking_conditions(judgment, {**template, 'selection_preferences': preferences})


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise SelectionError(reason)


def current_facts(request: dict, *, now: datetime) -> dict:
    """An actual session clock is observable; post-open acceptance is not inferred."""
    from .opening_preparation import TZ
    _require(now.utcoffset() is not None, 'PREPARED_POLICY_AWARE_TIME_REQUIRED')
    local = now.astimezone(TZ)
    date = request.get('trade_date')
    auction = (local.date().isoformat() == date and (9, 25) <= (local.hour, local.minute) < (9, 30))
    risk = request.get('account_risk') or {}
    return {'trade_date': date, 'session_phase': 'opening_auction' if auction else 'other',
            'account_risk_status': risk.get('status'), 'account_deploy_factor': risk.get('deploy_factor')}


def preview_conditions_hold(prepared: dict, *, trade_date: str, now: datetime) -> bool:
    """A producer has no account facts; never presume its template predicates."""
    template = prepared['draft'].get('policy_template')
    if template is None:
        return True  # Legacy preference-only preparation has no template gate.
    return (prepared['review'].get('policy_template_reviewed') is True
            and not unresolved_effects(template, prepared['draft'].get('selection_preferences', []))
            and ('analyst_judgment' not in template or prepared['review'].get('analyst_judgment_reviewed') is True)
            and conditions_hold(current_facts({'trade_date': trade_date}, now=now), template['request_conditions']))


def preview_risk(prepared: dict, *, trade_date: str, now: datetime) -> dict | None:
    """Only explicit reviewed conditions observable without an account can preview risk."""
    template = prepared['draft'].get('policy_template')
    if (not template or not preview_conditions_hold(prepared, trade_date=trade_date, now=now)
            or (template['buy_scale'] == 1 and not template['skip_codes'])):
        return None
    return {'buy_scale': template['buy_scale'], 'skip_codes': template['skip_codes'],
            'rationale': template['rationale'], 'conditions': template['request_conditions'],
            'authority': 0, 'publication': 'not_performed', 'account_allocation': 'not_performed'}


def validate_template(template: dict, reports: dict[str, dict]) -> None:
    _require(isinstance(template,dict) and set(template)-{'defer_if_no_effect', 'analyst_judgment'}==_TEMPLATE_FIELDS,
             'PREPARED_POLICY_TEMPLATE_INVALID')
    _require('defer_if_no_effect' not in template or type(template['defer_if_no_effect']) is bool,
             'PREPARED_POLICY_DEFER_FLAG_INVALID')
    scale = template['buy_scale']
    _require(type(scale) in (int,float) and 0<=scale<=1, 'PREPARED_POLICY_SCALE_INVALID')
    for name in ('skip_codes','exit_codes'):
        codes=template[name]
        _require(isinstance(codes,list) and len(codes)==len(set(codes))
                 and all(kol_policy._valid_code(code,'B') for code in codes), 'PREPARED_POLICY_CODES_INVALID')
    _require(isinstance(template['rationale'],str) and bool(template['rationale'].strip())
             and isinstance(template['invalidation_conditions'],list) and bool(template['invalidation_conditions'])
             and all(isinstance(v,str) and v.strip() for v in template['invalidation_conditions']),
             'PREPARED_POLICY_REASON_REQUIRED')
    ids=template['source_report_ids']
    _require(isinstance(ids,list) and bool(ids) and len(ids)==len(set(ids)) and set(ids)<=reports.keys(),
             'PREPARED_POLICY_SOURCE_REQUIRED')
    _require(isinstance(template['xiaocao_mode_overrides'],list) and isinstance(template['mode_mappings'],list)
             and isinstance(template['unresolved_semantic_conditions'],list), 'PREPARED_POLICY_LIST_REQUIRED')
    conditions=template['request_conditions']
    _require(isinstance(conditions,list), 'PREPARED_POLICY_CONDITIONS_REQUIRED')
    for condition in conditions:
        _require(isinstance(condition,dict) and set(condition)=={'field','op','value','evidence_ref'}
                 and condition['field'] in _FACT_FIELDS and isinstance(condition['evidence_ref'],str)
                 and bool(condition['evidence_ref'].strip()), 'PREPARED_POLICY_CONDITION_INVALID')
        op,value=condition['op'],condition['value']
        if condition['field']=='session_phase':
            _require(op=='eq' and value=='opening_auction', 'PREPARED_POLICY_PHASE_PREDICATE_INVALID')
        _require(op in {'eq','in','lt','lte','gt','gte'}, 'PREPARED_POLICY_OPERATOR_INVALID')
        values=value if op=='in' and isinstance(value,list) else [value]
        _require(op!='in' or isinstance(value,list) and bool(value), 'PREPARED_POLICY_VALUE_INVALID')
        _require(all(type(v) in (str,int,float,bool) and (type(v) not in (int,float) or math.isfinite(v))
                     for v in values) and (op in {'eq','in'} or type(value) in (int,float)),
                 'PREPARED_POLICY_VALUE_INVALID')
    if any(c['field']=='session_phase' and c['op']=='eq' and c['value']=='opening_auction' for c in conditions):
        dates=[c['value'] for c in conditions if c['field']=='trade_date' and c['op']=='eq']
        _require(len(dates)==1 and isinstance(dates[0],str), 'PREPARED_POLICY_AUCTION_DATE_REQUIRED')
        try:
            _require(date.fromisoformat(dates[0]).isoformat()==dates[0], 'PREPARED_POLICY_AUCTION_DATE_INVALID')
        except ValueError:
            raise SelectionError('PREPARED_POLICY_AUCTION_DATE_INVALID') from None


def _bound_template(prepared: dict, packet: dict, request: dict, now: datetime) -> tuple:
    from .opening_preparation import aware
    template = prepared['draft'].get('policy_template')
    _require(template is not None and prepared['review'].get('policy_template_reviewed') is True,
             'PREPARED_POLICY_NOT_REVIEWED')
    reports={r['report_id']:r for r in prepared['context']['reports']}
    validate_template(template,reports)
    if 'analyst_judgment' in template:
        from .analyst_judgment import validate_judgment
        validate_judgment(template['analyst_judgment'],
                          {**template, 'selection_preferences': prepared['draft'].get('selection_preferences', [])},
                          report_ids=set(template['source_report_ids']),
                          unresolved=template['unresolved_semantic_conditions'])
        _require(prepared['review'].get('analyst_judgment_reviewed') is True,
                 'PREPARED_POLICY_ANALYST_REVIEW_REQUIRED')
    source_matches = packet['source_fingerprint']==prepared['source_fingerprint']
    from xiaocao.live.morning_support import CURRENT_CONDITIONAL
    if request.get('judgment_mode') == CURRENT_CONDITIONAL:
        from .opening_preparation import _inputs, read_projection, viewpoint_units
        from xiaocao.runner_recovery import _hash
        current, projection = _inputs(Path(packet['current_input_path']))
        current_semantics = canonical_sha256(viewpoint_units(projection))
        prepared_semantics = canonical_sha256(viewpoint_units(read_projection(prepared['projection'])))
        _require(_hash(current)==packet['current_input_sha256']
                 and current['source_fingerprint']==packet['source_fingerprint']
                 and current['rules']==prepared['rules']
                 and packet.get('semantic_source_sha256')==current_semantics
                 and packet.get('prepared_semantic_source_sha256')==prepared_semantics,
                 'PREPARED_POLICY_SEMANTIC_SOURCE_BINDING_INVALID')
        source_matches = current_semantics == prepared_semantics
        if prepared.get('schema_version') == 'kol-opening-preparation.v2':
            from .rolling_preparation import validate_current_sources
            validate_current_sources(prepared, now=now)
    _require(packet['preparation_sha256']==prepared['preparation_sha256']
             and source_matches
             and all(not packet['delta'].get(name) for name in ('added','changed','removed')),
             'PREPARED_POLICY_SOURCE_DELTA_REQUIRES_WORKER')
    unsigned={k:v for k,v in request.items() if k not in {'request_id','request_sha256'}}
    _require(request.get('request_sha256')==kol_policy.decision_sha256(unsigned), 'PREPARED_POLICY_REQUEST_HASH_INVALID')
    packet_facts={k:v for k,v in unsigned.items() if k not in {'kol_inputs','dispatch_budget'}}
    _require(packet['request_facts_sha256']==canonical_sha256(packet_facts)
             and packet['packet_sha256']==canonical_sha256({k:v for k,v in packet.items() if k!='packet_sha256'}),
             'PREPARED_POLICY_PACKET_BINDING_INVALID')
    cutoff=aware(packet['cutoff'])
    from xiaocao.live.morning_support import support_deadline
    cutoff=min(cutoff,support_deadline(request))
    _require(now.utcoffset() is not None and aware(request['requested_at'])<=now<cutoff
             and now<aware(prepared['draft']['valid_until']), 'PREPARED_POLICY_ORIGINAL_DEADLINE')
    binding={k:request.get('freeze',{}).get(k) for k in kol_policy.SELECTION_BINDING_FIELDS}
    source_date_matches = (prepared.get('schema_version') == 'kol-opening-preparation.v2'
                           or prepared['binding']['trade_date'] == request['trade_date'])
    _require(binding['snapshot_sha256']==request.get('freeze_sha256')
             and binding['market_date']==request['trade_date'] and source_date_matches,
             'PREPARED_POLICY_FREEZE_BINDING_INVALID')
    facts=current_facts(request, now=now)
    _require(conditions_hold(facts,template['request_conditions']), 'PREPARED_POLICY_CURRENT_CONDITION_UNPROVEN')
    preferences=prepared['draft'].get('selection_preferences',[])
    _require(packet.get('selection_preferences',[])==preferences, 'PREPARED_POLICY_PREFERENCE_DELTA')
    ids=set(template['source_report_ids'])
    _require(all(p['source_report_id'] in ids for p in preferences)
             and all(p.get('source_report_id') in ids for p in template['xiaocao_mode_overrides']),
             'PREPARED_POLICY_EFFECT_SOURCE_NOT_CITED')
    return template,reports,binding,preferences


def defer_no_effect(prepared: dict, packet: dict, request: dict, *, now: datetime) -> dict:
    """Skip optional inference only under a separately reviewed baseline fallback.

    Existing valid policy and every deterministic trading gate still apply.
    This never declares a completed neutral judgment or grants policy authority.
    """
    template,_,binding,preferences = _bound_template(prepared,packet,request,now)
    _require(template.get('defer_if_no_effect') is True
             and 'analyst_judgment' not in template
             and prepared['review'].get('deferred_overlay_reviewed') is True,
             'PREPARED_DEFER_NOT_REVIEWED')
    _require(template['buy_scale']==1 and not template['skip_codes'] and not template['exit_codes']
             and not template['xiaocao_mode_overrides'], 'PREPARED_DEFER_RISK_EFFECT_PRESENT')
    from .selection import select_candidates
    selection = select_candidates(request['candidates'],preferences,trade_date=request['trade_date'],
                                  freeze_sha256=binding['snapshot_sha256'])
    _require(not any(p['status']=='applied' for p in selection.receipt['preferences']),
             'PREPARED_DEFER_SELECTION_EFFECT_PRESENT')
    value={'schema_version':'kol-prepared-deferred-overlay.v1','authority':0,'status':'deferred',
        'reason':'NO_EXECUTABLE_PREPARED_KOL_EFFECT','request_sha256':request['request_sha256'],
        'preparation_sha256':prepared['preparation_sha256'],'source_fingerprint':prepared['source_fingerprint'],
        'known_unresolved_conditions':template['unresolved_semantic_conditions'],
        'observed_at':now.isoformat(),'fallback':'original_baseline_under_current_policy',
        'semantic_review_completed':False,'model_dispatch':'not_performed','publication':'not_performed'}
    return {**value,'sha256':canonical_sha256(value)}


def materialize(prepared: dict, packet: dict, request: dict, *, now: datetime) -> dict:
    """Caller supplies already validated immutable inputs and the actual clock."""
    from .opening_preparation import aware
    from .trading_decision import _source
    started = perf_counter()
    template,reports,binding,preferences = _bound_template(prepared,packet,request,now)
    _require(not unresolved_effects(template, preferences), 'PREPARED_POLICY_SEMANTIC_REVIEW_NEEDED')
    ids=set(template['source_report_ids'])
    until=min(aware(prepared['draft']['valid_until']),aware(request['trade_date']+'T11:30:00+08:00'))
    if any(c['field']=='session_phase' and c['op']=='eq' and c['value']=='opening_auction'
           for c in template['request_conditions']):
        until=min(until,aware(request['trade_date']+'T09:30:00+08:00'))
    draft={'schema_version':kol_policy.SELECTION_SCHEMA_VERSION,
        'decision_id':'prepared-'+request['request_sha256'][:24], 'agent_id':prepared['worker_id'],
        'book':'B','runtime':request['runtime'],'as_of':now.astimezone(timezone.utc).isoformat().replace('+00:00','Z'),
        'valid_until':until.astimezone(timezone.utc).isoformat().replace('+00:00','Z'),
        **copy.deepcopy({key:template[key] for key in _EFFECT_FIELDS}),
        **({'analyst_judgment': copy.deepcopy(template['analyst_judgment'])}
           if 'analyst_judgment' in template else {}),
        'source_refs':[_source(reports[rid]) for rid in sorted(ids)],
        'selection_preferences':copy.deepcopy(preferences),'selection_binding':binding,
        'morning_request_sha256':request['request_sha256'],
        'prepared_semantics_sha256':prepared['preparation_sha256'],
        'current_checks':[{'claim':'Reviewed preparation unchanged; explicit current request predicates hold.',
            'observed_at':aware(request['requested_at']).astimezone(timezone.utc).isoformat().replace('+00:00','Z'),
            'evidence_ref':'request-sha256:'+request['request_sha256'],
            'verdict':'supports'}]}
    return {'schema_version':'kol-prepared-policy-draft.v1','authority':0,'status':'independent_review_required',
        'request_sha256':request['request_sha256'],'decision':draft,
        'context_sha256':prepared['context']['context_sha256'],
        'source_coverage':{'cited_report_count':len(ids),
            'registered_report_count':len(prepared['context'].get('report_index',[]))},
        'review':'not_performed','source_verification':'not_performed','publication':'not_performed',
        'elapsed_seconds':perf_counter()-started}
