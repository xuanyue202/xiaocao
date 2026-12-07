"""Request-bound optional-support failure feedback; no policy or order authority."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from xiaocao.utils.atomic_files import atomic_write
from .kol_policy import decision_sha256
from .morning_support import conditional_first, support_deadline


def _request_sha(request: dict) -> str:
    body = {k:v for k,v in request.items() if k not in {'request_id', 'request_sha256'}}
    sha = decision_sha256(body)
    if request.get('request_sha256') != sha:
        raise ValueError('MORNING_SUPPORT_OUTCOME_REQUEST_INVALID')
    return sha


def publication_failed(policy_root: Path, request: dict, decision: dict, *, now: datetime) -> None:
    """A failed optional publication must not leave its consumer waiting two minutes."""
    if not conditional_first(request):
        return
    sha = _request_sha(request)
    requested = datetime.fromisoformat(request['requested_at'].replace('Z', '+00:00'))
    if (decision.get('morning_request_sha256') != sha
            or decision.get('runtime') != request.get('runtime')
            or decision.get('book') != request.get('book', 'B')
            or not requested <= now < support_deadline(request)):
        return
    path = policy_root.parent / 'support_outcomes' / (sha+'.json')
    # Preserve the first failure, including its original observation clock.
    if path.exists():
        read_outcome(policy_root, request, now=now)
        return
    value = dict(schema_version='kol-morning-support-outcome.v1', authority=0, status='deferred',
        request_sha256=sha, decision_sha256=decision_sha256(decision), observed_at=now.isoformat(),
        reason='KOL_CURRENT_PUBLICATION_FAILED', publication='not_confirmed',
        fallback='original_baseline_under_current_policy')
    value['sha256'] = decision_sha256(value)
    atomic_write(path, json.dumps(value, ensure_ascii=False, sort_keys=True).encode(), immutable=True)


def read_outcome(policy_root: Path, request: dict, *, now: datetime) -> dict | None:
    if not conditional_first(request):
        return None
    sha = _request_sha(request)
    path = policy_root.parent / 'support_outcomes' / (sha+'.json')
    if not path.exists():
        return None
    if path.is_symlink():
        raise ValueError('MORNING_SUPPORT_OUTCOME_INVALID')
    value = json.loads(path.read_bytes())
    observed = datetime.fromisoformat(value['observed_at'].replace('Z', '+00:00'))
    requested = datetime.fromisoformat(request['requested_at'].replace('Z', '+00:00'))
    if (value.get('sha256') != decision_sha256({k:v for k,v in value.items() if k!='sha256'})
            or value.get('request_sha256') != sha or value.get('authority') != 0
            or value.get('schema_version') != 'kol-morning-support-outcome.v1'
            or value.get('status') != 'deferred' or value.get('reason') != 'KOL_CURRENT_PUBLICATION_FAILED'
            or not requested <= observed <= now or observed >= support_deadline(request)):
        raise ValueError('MORNING_SUPPORT_OUTCOME_INVALID')
    return value
