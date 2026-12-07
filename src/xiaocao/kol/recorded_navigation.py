"""Prepare the entitled recorded-course list in the existing OpenCLI session.

Only visible controls are used. Full page state stays in memory and is never
returned or logged; a failed/ambiguous operation is left for agent inspection.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable


class NavigationPolicyDenied(RuntimeError):
    pass


def _visible_ref(state: str, text: str) -> str | None:
    lines = state.splitlines()
    hits = [index for index, line in enumerate(lines) if f'<span>{text}</span>' in line]
    if len(hits) != 1:
        return None
    index = hits[0]
    match = re.search(r'\[(\d+)\]<span>', lines[index])
    if match:
        return match.group(1)
    level = len(lines[index]) - len(lines[index].lstrip())
    for line in reversed(lines[max(0, index - 12):index]):
        indent = len(line) - len(line.lstrip())
        if indent >= level:
            continue
        level = indent
        match = re.search(r'\[(\d+)\]<div role=button\b', line)
        if match:
            return match.group(1)
    return None


def prepare_recent_course_list(course_url: str, *, run: Callable = subprocess.run) -> str:
    """Sort the known course list newest-first without opening a lesson.

    On any ambiguity stop; the existing agent exchange must inspect the page.
    It never retries a failed click or turns a page warning into login evidence.
    """
    base = ['npx', '--yes', '@jackwener/opencli@1.8.6',
            'browser', 'xiaocao-recorded-course']

    def call(*args):
        try:
            result = run(base + list(args), capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if re.search(r'(?<![A-Za-z0-9_])(?:[A-Za-z0-9_]*policy_denied|permission_denied)(?![A-Za-z0-9_])',
                     (result.stdout or '') + '\n' + (result.stderr or ''), re.I):
            raise NavigationPolicyDenied('course navigation operation denied')
        if result.returncode != 0:
            return None
        return result.stdout

    if call('open', course_url, '--window', 'foreground') is None:
        return 'navigation_unverified'
    state = call('state', '--window', 'foreground')
    if state is None:
        return 'navigation_unverified'
    if '登录 eLink' in state:
        return 'login_surface_observed'
    # A redirect or preview is not authority to operate unrelated controls.
    if 'URL: ' + course_url not in state.splitlines():
        return 'navigation_unverified'
    sort = _visible_ref(state, '排序')
    if sort is None:
        return 'navigation_unverified'
    result = call('click', sort)
    try:
        clicked = json.loads(result or '{}')
    except (TypeError, ValueError):
        return 'navigation_unverified'
    if (not isinstance(clicked, dict) or clicked.get('clicked') is not True
            or type(clicked.get('matches_n')) is not int or clicked['matches_n'] != 1):
        return 'navigation_unverified'
    state = call('state', '--window', 'foreground')
    if state is None or 'URL: ' + course_url not in state.splitlines():
        return 'navigation_unverified'
    reverse = _visible_ref(state, '倒序')
    if reverse is None:
        return 'navigation_unverified'
    result = call('click', reverse)
    try:
        clicked = json.loads(result or '{}')
    except (TypeError, ValueError):
        return 'navigation_unverified'
    if (not isinstance(clicked, dict) or clicked.get('clicked') is not True
            or type(clicked.get('matches_n')) is not int or clicked['matches_n'] != 1):
        return 'navigation_unverified'
    state = call('state', '--window', 'foreground')
    if state is None or 'URL: ' + course_url not in state.splitlines():
        return 'navigation_unverified'
    numbers = re.findall(r'<div>(\d+)\.\s', state)
    if len(numbers) < 2 or int(numbers[0]) <= int(numbers[1]):
        return 'navigation_unverified'
    return 'descending_list_observed'
