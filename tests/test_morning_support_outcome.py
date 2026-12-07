"""Failure feedback shortens optional waiting and never creates a policy."""
from datetime import datetime, timedelta

import pytest

from xiaocao.live.kol_policy import decision_sha256
from xiaocao.live.morning_support_outcome import publication_failed, read_outcome


def inputs():
    now = datetime.fromisoformat('2026-12-07T09:25:40+08:00')
    request = dict(book='B', runtime='live', trade_date='2026-12-07', judgment_mode='conditional_first_v2',
        requested_at=now.isoformat(), entry_deadline='2026-12-07T11:30:00+08:00', max_wait_seconds=120,
        review_wait_until='2026-12-07T09:27:30+08:00')
    request['request_sha256'] = decision_sha256(request)
    decision = dict(book='B', runtime='live', morning_request_sha256=request['request_sha256'])
    return request, decision, now


def test_feedback_preserves_first_failure_and_is_scoped_to_exact_request(tmp_path):
    request, decision, now = inputs()
    root = tmp_path/'decisions'
    publication_failed(root, request, decision, now=now)
    original = read_outcome(root, request, now=now)
    assert original['status'] == 'deferred' and original['authority'] == 0
    assert not root.exists()  # No policy publication or authorization.
    publication_failed(root, request, decision, now=now+timedelta(seconds=1))
    assert read_outcome(root, request, now=now+timedelta(seconds=1)) == original
    foreign = {**request, 'runtime': 'paper'}
    foreign['request_sha256'] = decision_sha256({k:v for k,v in foreign.items() if k!='request_sha256'})
    assert read_outcome(root, foreign, now=now) is None


@pytest.mark.parametrize('damage', ['request_hash', 'decision_request', 'runtime', 'late', 'early', 'legacy'])
def test_unbound_or_late_failure_cannot_interrupt_another_request(tmp_path, damage):
    request, decision, now = inputs()
    if damage == 'request_hash': request['request_sha256'] = 'f'*64
    elif damage == 'decision_request': decision['morning_request_sha256'] = 'f'*64
    elif damage == 'runtime': decision['runtime'] = 'paper'
    elif damage == 'late': now += timedelta(minutes=2)
    elif damage == 'early': now -= timedelta(seconds=1)
    else: request.pop('judgment_mode')
    if damage == 'request_hash':
        with pytest.raises(ValueError): publication_failed(tmp_path/'decisions', request, decision, now=now)
    else:
        publication_failed(tmp_path/'decisions', request, decision, now=now)
    assert not list(tmp_path.rglob('*.json'))


def test_corrupt_feedback_is_not_consumed(tmp_path):
    request, decision, now = inputs()
    root = tmp_path/'decisions'
    publication_failed(root, request, decision, now=now)
    path = next((tmp_path/'support_outcomes').glob('*.json'))
    path.write_text(path.read_text().replace('KOL_CURRENT_PUBLICATION_FAILED', 'forged'))
    with pytest.raises(ValueError, match='INVALID'): read_outcome(root, request, now=now)


def test_paper_blocked_policy_cannot_be_downgraded_by_optional_failure(owner, monkeypatch):
    from tests.test_paper_morning_kol import start
    from xiaocao.live import paper_morning_kol
    review = start(owner)
    request = review.request
    publication_failed(owner[0]['root']/'output/live/kol_policy/decisions', request,
        {'book':'B', 'runtime':'paper', 'morning_request_sha256':request['request_sha256']}, now=owner[3][0])
    monkeypatch.setattr(paper_morning_kol.kol_policy, 'load_decision', lambda *a, **kw:
                        {'status':'blocked', 'reason':'KOL_POLICY_BLOCKED: exact invalid policy'})
    assert review.tick()
    assert review.receipt['status'] == 'blocked'
    assert 'exact invalid policy' in review.receipt['reason']


from tests.test_paper_morning_kol import case, owner  # noqa: E402,F401
