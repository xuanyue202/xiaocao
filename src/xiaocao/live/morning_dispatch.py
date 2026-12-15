"""Assemble a warm-worker handoff; never dispatch a model or authorize policy."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from xiaocao.kol.opening_preparation import aware, canonical_sha256, write_artifact
from xiaocao.utils.atomic_files import atomic_write
from .morning_observability import review_brief


def deferred_dispatch(request: dict, request_path: Path, *, now: datetime, reason: str) -> Path:
    """A version-bound optional-support failure is terminal, never semantic approval."""
    from .morning_support import conditional_first
    if not conditional_first(request):
        raise ValueError('MORNING_DISPATCH_CONDITIONAL_MODE_REQUIRED')
    deferred = {'schema_version': 'kol-prepared-deferred-overlay.v1', 'authority': 0,
        'status': 'deferred', 'reason': reason, 'request_sha256': request['request_sha256'],
        'observed_at': now.isoformat(), 'fallback': 'original_baseline_under_current_policy',
        'semantic_review_completed': False, 'model_dispatch': 'not_performed', 'publication': 'not_performed'}
    deferred['sha256'] = canonical_sha256(deferred)
    value = {'schema_version': 'morning-warm-dispatch.v1', 'authority': 0,
        'request_sha256': request['request_sha256'], 'request_path': str(request_path.resolve()),
        'prepared_at': now.isoformat(), 'cutoff': request['review_wait_until'],
        'next_action': 'continue_original_baseline_deferred', 'deferred_overlay': deferred,
        'actual_dispatch': 'not_performed', 'publication': 'not_performed', 'tool_arguments': None}
    value['sha256'] = canonical_sha256(value)
    path = request_path.with_suffix('.dispatch.json')
    atomic_write(path, json.dumps(value, ensure_ascii=False, sort_keys=True).encode(), immutable=True)
    return path


def write_warm_dispatch(request: dict, request_path: Path, *, now: datetime) -> Path | None:
    from .morning_support import conditional_first
    if not conditional_first(request):
        return _assemble_dispatch(request, request_path, now=now)
    try:
        path = _assemble_dispatch(request, request_path, now=now)
        if path is not None:
            return path
        reason = 'CONDITIONAL_PREPARATION_UNAVAILABLE'
    except (OSError, ValueError, KeyError, TypeError) as exc:
        reason = 'CONDITIONAL_PREPARATION_UNAVAILABLE:' + type(exc).__name__ + ':' + str(exc)
    return deferred_dispatch(request, request_path, now=now, reason=reason)


def _assemble_dispatch(request: dict, request_path: Path, *, now: datetime) -> Path | None:
    inputs = request.get('kol_inputs') or {}
    packet_path = inputs.get('packet_path')
    worker = inputs.get('warm_worker')
    if not packet_path:
        return None
    packet = json.loads(Path(packet_path).read_bytes())
    shared = packet.get('preparation_adoption')
    if not worker and not shared:
        return None
    from .morning_support import support_deadline
    cutoff = support_deadline(request)
    if now.utcoffset() is None or not aware(request['requested_at']) <= now < cutoff:
        raise ValueError('MORNING_DISPATCH_ORIGINAL_CUTOFF')
    original_facts = {k:v for k,v in request.items()
                      if k not in {'kol_inputs', 'dispatch_budget', 'request_id', 'request_sha256'}}
    if (packet.get('packet_sha256') != inputs.get('packet_sha256')
            or packet.get('packet_sha256') != canonical_sha256({k:v for k,v in packet.items() if k!='packet_sha256'})
            or (not shared and packet.get('worker_id') != worker) or packet.get('cutoff') != request['review_wait_until']
            or packet.get('request_facts_sha256') != canonical_sha256(original_facts)):
        raise ValueError('MORNING_DISPATCH_PACKET_BINDING_MISMATCH')
    if shared:
        from xiaocao.kol.preparation_adoption import read_adoption
        adopted = read_adoption(Path(shared['path']), Path(packet['preparation_path']),
                                Path(packet['current_input_path']), now=now)
        if (worker is not None or request.get('runtime') not in {'paper', 'live'}
                or adopted['adoption_sha256'] != shared.get('sha256')
                or adopted['binding'] != request.get('binding')):
            raise ValueError('MORNING_DISPATCH_ADOPTION_BINDING_MISMATCH')
    path = request_path.with_suffix('.dispatch.json')
    identifier = request['request_sha256']
    # Ordinary COLD remains gated; the reviewed source-bound v2 exception is
    # intentional. A blanket COLD ban would contradict the consuming policy.
    message = (
        f'原冻结评审现已就绪。立即读取这一个由原runner装配的authority=0交接文件：{path.resolve()}。'
        f'原请求{identifier}，截止{cutoff.isoformat()}；只复核相关已准备结论、全部delta与当前账户/风险事实。'
        '复用未变化准备，不重扫完整来源。引用必须精确核验，正式决策仍须父级独立复核后在原截止前发布。'
        '预算不足就保留明确降级；不回填。普通COLD门保留，仅已验证v2小草显式模式跟随可恢复COLD；'
        'UNKNOWN模式及账户、行情、资金、风险和精确一次门不变。这个文件不是实际dispatch或政策采用证明。'
    )
    current_snapshot = request.get('xiaocao_morning_snapshot') or {}
    if current_snapshot.get('status') == 'available' and current_snapshot.get('views'):
        from xiaocao.kol.morning_snapshot import validate_live_decision_input
        current_snapshot = validate_live_decision_input(
            current_snapshot, trade_date=request['trade_date'], as_of=now)
        message += (
            '本次原请求还带有已校验的xiaocao_morning_snapshot当前输入；必须读取其全量替换views、'
            '来源哈希、时效、缺口和冲突。它仍是authority=0，只有明确且可独立复核的冻结候选/模式映射'
            '才可提出效果；不得补全未说出的代码、模式、仓位或下单权限。'
        )
    value = {'schema_version':'morning-warm-dispatch.v1','authority':0,
        'request_sha256':identifier,'request_path':str(request_path.resolve()),
        'prepared_at':now.isoformat(),'cutoff':cutoff.isoformat(),
        'remaining_seconds_at_assembly':(cutoff-now).total_seconds(),
        'brief':review_brief(request),'packet':packet,
        'tool_arguments':{'target':worker,'message':message},
        'actual_dispatch':'not_observed','publication':'not_observed'}
    if current_snapshot.get('status') == 'available' and current_snapshot.get('views'):
        # Current live speech did not exist when the rolling historical brief
        # was prepared.  Give the bounded current reviewer the exact immutable
        # request/snapshot instead of pretending the historical no-effect
        # template reviewed it.  This is still model input, not a policy draft.
        review_input = {
            'schema_version': 'kol-current-morning-snapshot-review-input.v1',
            'authority': 0, 'status': 'independent_current_review_required',
            'request_sha256': identifier,
            'current_request': {k:v for k,v in request.items()
                                if k not in {'kol_inputs', 'dispatch_budget'}},
            'morning_snapshot': current_snapshot,
            'prepared_conclusions': {k:packet.get(k) for k in (
                'implications', 'synthesis', 'invalidated_implications',
                'invalidated_synthesis', 'source_coverage_limits',
                'followup_conditions', 'delta')},
            'constraints': {
                'frozen_candidates_only': True, 'authority': 0,
                'ordinary_cold_gate_unchanged_without_reviewed_explicit_mapping': True,
                'account_risk_execution_gates_unchanged': True,
                'publication_and_execution_not_performed': True,
            },
            'instruction': (
                'Read the full-replacement current morning snapshot and the exact frozen request. '
                'Assess current applicability only; do not rescan historical sources. A view without '
                'an explicit, independently supportable code/mode mapping cannot override COLD or '
                'create a policy effect. Return an authority-zero assessment for parent review.'),
        }
        review_input['review_input_sha256'] = canonical_sha256(review_input)
        review_input_path = write_artifact(
            request_path.parent, review_input, '.current-review-input.json')
        message += f'只读取当前评审文件：{review_input_path}；先核验其review_input_sha256。'
        tool_arguments = ({'target': worker, 'message': message} if worker else {
            'task_name': request['runtime'] + '_kol_current_' + identifier[:12],
            'model': 'gpt-6-sol', 'reasoning_effort': 'xhigh', 'fork_turns': 'none',
            'message': message,
        })
        value.update(next_action='dispatch_current_worker', tool_arguments=tool_arguments,
                     current_review_input_path=str(review_input_path),
                     current_review_input_sha256=review_input['review_input_sha256'])
        value['sha256'] = canonical_sha256(value)
        atomic_write(path,json.dumps(value,ensure_ascii=False,sort_keys=True).encode(),immutable=True)
        return path
    try:
        from xiaocao.kol.opening_preparation import read_preparation
        from xiaocao.kol.prepared_policy import materialize, defer_no_effect
        prepared = read_preparation(Path(packet['preparation_path']), now=now)
        deferred = None
        # An attributed judgment is intentionally ineligible for no-effect
        # deferral. Do not repeat full semantic binding before materialization.
        if 'analyst_judgment' not in prepared['draft'].get('policy_template', {}):
            try:
                deferred = defer_no_effect(prepared,packet,request,now=now)
            except ValueError:
                deferred = None
        if deferred is not None:
            value.update(next_action='continue_original_baseline_deferred', deferred_overlay=deferred)
        else:
            candidate = materialize(prepared,packet,request,now=now)
            from xiaocao.kol.decision_review_packet import build
            review_input = build(prepared, packet, request, candidate['decision'])
            review_input_path = write_artifact(request_path.parent,review_input,'.current-review-input.json')
            context_path = write_artifact(request_path.parent,prepared['context'],'.publication-context.json')
            decision_path = write_artifact(request_path.parent,candidate['decision'],'.decision.json')
            from .kol_policy import decision_sha256
            candidate.update(context_path=str(context_path),decision_path=str(decision_path),
                review_input_path=str(review_input_path),review_input_sha256=review_input['review_input_sha256'],
                decision_sha256=decision_sha256(candidate['decision']))
            candidate_path = write_artifact(request_path.parent,candidate,'.prepared-policy.json')
            value.update(next_action='independently_review_prepared_draft',
                prepared_policy_path=str(candidate_path), prepared_policy_sha256=canonical_sha256(candidate))
    except (OSError,ValueError,KeyError,TypeError) as exc:
        from .morning_support import conditional_first
        if conditional_first(request):
            # Never turn missing/new semantics into a post-freeze model task.
            return deferred_dispatch(request, request_path, now=now,
                reason='CONDITIONAL_PLAN_NOT_EXECUTABLE:' + type(exc).__name__ + ':' + str(exc))
        value.update(next_action='dispatch_warm_worker', prepared_policy_unavailable=type(exc).__name__+':'+str(exc))
        if shared:
            # Source reasoning is reusable; an APP child is not addressable
            # from a different Paper thread. Only current applicability is new.
            value.update(next_action='dispatch_current_worker', tool_arguments={
                'task_name': request['runtime'] + '_kol_current_' + identifier[:12],
                'model': 'gpt-6-sol', 'reasoning_effort': 'xhigh', 'fork_turns': 'none',
                'message': message + '共享准备已完成全量来源阅读；只处理本请求当前适用性及delta，不重做完整来源准备。'})
    delivered = None
    warm_path = inputs.get('current_warmup_path')
    if value['next_action'] == 'dispatch_current_worker' and warm_path:
        from .current_review import deliver
        try:
            delivered = deliver(Path(warm_path).parent, request, path, now=now, publish=False)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Readiness is supporting evidence. Its failure must leave the
            # original current analyst route usable within the same cutoff.
            value['current_warmup_unavailable'] = type(exc).__name__
        if delivered is not None:
            value.update(next_action='await_preloaded_current_worker',
                         current_worker_id=delivered['worker_id'],
                         delivery=delivered, tool_arguments=None)
    value['sha256'] = canonical_sha256(value)
    atomic_write(path,json.dumps(value,ensure_ascii=False,sort_keys=True).encode(),immutable=True)
    if delivered is not None:
        deliver(Path(warm_path).parent, request, path, now=now)
    return path


def read_deferred_overlay(path: Path, request_sha256: str) -> dict | None:
    """Validate the exact generated supporting directive before skipping a wait."""
    if path.is_symlink():
        raise ValueError('MORNING_DISPATCH_DEFER_PATH_INVALID')
    value=json.loads(path.read_bytes())
    if (value.get('sha256')!=canonical_sha256({k:v for k,v in value.items() if k!='sha256'})
            or value.get('request_sha256')!=request_sha256):
        raise ValueError('MORNING_DISPATCH_DEFER_HASH_INVALID')
    if value.get('next_action')!='continue_original_baseline_deferred':
        return None
    deferred=value['deferred_overlay']
    if (deferred.get('sha256')!=canonical_sha256({k:v for k,v in deferred.items() if k!='sha256'})
            or deferred.get('request_sha256')!=request_sha256 or deferred.get('authority')!=0
            or deferred.get('status')!='deferred' or deferred.get('semantic_review_completed') is not False):
        raise ValueError('MORNING_DISPATCH_DEFER_BINDING_INVALID')
    return deferred
