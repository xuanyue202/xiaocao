import json
from types import SimpleNamespace

import pytest

from xiaocao.kol.recorded_navigation import NavigationPolicyDenied, prepare_recent_course_list


COURSE = 'https://example.h5.xiaoeknow.com/p/course/ecourse/course_example?app_id=example&sub_course_list_mode=0'


def response(output='', *, code=0, error=''):
    return SimpleNamespace(stdout=output, stderr=error, returncode=code)


def runner(replies, calls):
    iterator = iter(replies)
    def run(args, **kwargs):
        calls.append(args)
        assert kwargs['capture_output'] is True and kwargs['timeout'] == 20
        return next(iterator)
    return run


def test_recent_course_navigation_sorts_only_the_visible_course_list(monkeypatch):
    calls = []
    replies = [response('{}'),
               response(f'URL: {COURSE}\n  [12]<span>排序</span>\n'),
               response(json.dumps({'clicked': True, 'matches_n': 1})),
               response(f'URL: {COURSE}\n    [85]<div role=button tabindex=0 />\n      <div />\n        <span>倒序</span>\n'),
               response(json.dumps({'clicked': True, 'matches_n': 1})),
               response(f'URL: {COURSE}\n  <div>55. 12月7日早盘</div>\n  <div>54. 12月6日复盘</div>\n')]
    assert prepare_recent_course_list(COURSE, run=runner(replies, calls)) == 'descending_list_observed'
    assert [x[5] for x in calls] == ['open', 'state', 'click', 'state', 'click', 'state']
    assert calls[2][-1] == '12' and calls[4][-1] == '85'


def test_login_and_wrong_course_never_trigger_sort_click(monkeypatch):
    for state, expected in [
        ('URL: https://example/login\n<div>登录 eLink</div>', 'login_surface_observed'),
        (f'URL: {COURSE}&other=1\n[12]<span>排序</span>', 'navigation_unverified'),
    ]:
        calls = []
        assert prepare_recent_course_list(COURSE, run=runner([response('{}'), response(state)], calls)) == expected
        assert [x[5] for x in calls] == ['open', 'state']


@pytest.mark.parametrize('code', ['browser_security_policy_denied', 'site_policy_denied', 'permission_denied'])
def test_policy_denial_is_not_retried_or_silently_downgraded(monkeypatch, code):
    calls = []
    with pytest.raises(NavigationPolicyDenied):
        prepare_recent_course_list(COURSE, run=runner([
            response('{}'), response(f'URL: {COURSE}\n[12]<span>排序</span>'),
            response(code=1, error=code),
        ], calls))
    assert [x[5] for x in calls] == ['open', 'state', 'click']


def test_ambiguous_sort_and_click_outcome_stop_before_further_actions(monkeypatch):
    calls = []
    states = [response('{}'), response(f'URL: {COURSE}\n[12]<span>排序</span>\n[13]<span>排序</span>')]
    assert prepare_recent_course_list(COURSE, run=runner(states, calls)) == 'navigation_unverified'
    assert len(calls) == 2
    calls = []
    states = [response('{}'), response(f'URL: {COURSE}\n[12]<span>排序</span>'),
              response(json.dumps({'clicked': True, 'matches_n': 2}))]
    assert prepare_recent_course_list(COURSE, run=runner(states, calls)) == 'navigation_unverified'
    assert len(calls) == 3


def test_redirect_after_opening_sort_menu_never_clicks_foreign_control():
    calls = []
    states = [response('{}'), response(f'URL: {COURSE}\n[12]<span>排序</span>'),
              response(json.dumps({'clicked': True, 'matches_n': 1})),
              response('URL: https://example/other\n[85]<span>倒序</span>')]
    assert prepare_recent_course_list(COURSE, run=runner(states, calls)) == 'navigation_unverified'
    assert len(calls) == 4


def test_policy_denial_even_with_zero_exit_stops():
    calls = []
    with pytest.raises(NavigationPolicyDenied):
        prepare_recent_course_list(COURSE, run=runner([response('browser_security_policy_denied')], calls))
    assert len(calls) == 1
