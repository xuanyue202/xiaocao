import hashlib
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from xiaocao.research import pool_observation as obs

DAY = "2026-12-01"
PREV = "2026-11-30"
OLD = ["000001.XSHE"]
NEW = ["000002.XSHE"]


class Clock:
    def __init__(self, t):
        self.value = datetime.fromisoformat(DAY + "T" + t).replace(
            tzinfo=ZoneInfo("Asia/Shanghai")
        )

    def now(self):
        return self.value

    def sleep(self, n):
        self.value += timedelta(seconds=n)


class Quotes:
    def __init__(self, clock):
        self.clock = clock
        self.reads = []

    def get_code_list_v2(self, day, group, hpqb, lpdx):
        self.reads.append((day, group))
        return list(
            OLD if (day == PREV or self.clock.now().strftime("%H%M") == "0927") else NEW
        )

    def sort_v2(self, codes, sort_id, date):
        assert sort_id == 37 and date == DAY
        return ["600519.XSHG", *reversed(codes)]

    def get_xiao_cao_index_v2(self, day, codes):
        assert day == DAY and len(codes) <= 80
        return [
            {"code": c, "jsjl": -12.5, "xcjw": int(c[:6]), "tradeDate": int(day.replace("-", ""))}
            for c in reversed(codes)
        ]


def test_natural_memberships_and_exact_comparisons(tmp_path, monkeypatch):
    clock = Clock("09:26:00")
    q = Quotes(clock)
    monkeypatch.setattr(
        obs,
        "opening_members",
        lambda *_: {"pools": {g: {"codes": OLD} for g in obs.GROUPS}},
    )

    def observe(early):
        return obs.observe_session(
            tmp_path,
            tmp_path,
            DAY,
            PREV,
            early,
            "unused",
            clock=clock.now,
            sleep=clock.sleep,
            client=q,
        )

    assert all(v["complete"] for v in observe(True).values())
    assert len(q.reads) == 9
    observe(True)
    clock.value = clock.value.replace(hour=15, minute=22)
    assert observe(False)["1517"]["complete"]
    assert len(q.reads) == 15
    r = json.loads((tmp_path / DAY / "1517.json").read_text())
    assert r["relay_ranking"]["ordered_codes"] == NEW
    assert r["relay_ranking"]["status"] == "observed"
    # Incomplete optional low-absorption metrics do not erase the pool/relay proof.
    assert r['low_absorption']['status'] == 'missing_metrics'
    by = r["comparisons"]["jieli"]
    assert (
        by["opening"]["prior_date"]["equal"]
        and not by["opening"]["same_date_afternoon"]["equal"]
    )
    assert (
        by["0927"]["prior_date"]["equal"] and by["0932"]["same_date_afternoon"]["equal"]
    )
    observe(False)
    assert len(q.reads) == 15

    # Original membership-only receipts keep their evidence and never trigger late reads.
    path = tmp_path / DAY / "1517.json"
    r.pop("relay_ranking")
    r.pop('low_absorption')
    r.pop("receipt_sha256")
    r["receipt_sha256"] = hashlib.sha256(obs.encoded(r)).hexdigest()
    legacy = obs.encoded(r)
    path.write_bytes(legacy)
    summary = observe(False)["1517"]
    assert summary["complete"] and summary["relay_rank_status"] == "legacy_unobserved"
    assert summary['low_absorption_status'] == 'legacy_unobserved'
    assert path.read_bytes() == legacy and len(q.reads) == 15


def test_missed_windows_and_empty_never_match(tmp_path, monkeypatch):
    clock = Clock("15:32:03")
    q = Quotes(clock)
    monkeypatch.setattr(
        obs,
        "opening_members",
        lambda *_: {"pools": {g: {"codes": OLD} for g in obs.GROUPS}},
    )
    result = obs.observe_session(
        tmp_path,
        tmp_path,
        DAY,
        PREV,
        False,
        "unused",
        clock=clock.now,
        sleep=clock.sleep,
        client=q,
    )
    assert not q.reads and not result["1517"]["complete"]
    r = json.loads((tmp_path / DAY / "1517.json").read_text())
    assert r["comparisons"]["dixi"]["0932"]["same_date_afternoon"] is None
    assert obs.membership_match([], []) is None


def test_late_and_failed_provider_reads_remain_gaps():
    clock = Clock("09:27:00")

    class Mixed:
        def get_code_list_v2(self, day, group, *args):
            if group == "jieli":
                raise OSError("unavailable")
            if group == "dixi":
                return []
            clock.sleep(61)
            return NEW

    items = obs.fetch_pools(
        Mixed(), DAY, clock.now() + timedelta(seconds=60), clock.now
    )
    assert [r["status"] for r in items.values()] == [
        "read_error",
        "empty_unconfirmed",
        "late_response",
    ]


def test_misplaced_intact_receipt_cannot_supply_a_different_slot(tmp_path, monkeypatch):
    clock = Clock("09:26:00")
    q = Quotes(clock)
    monkeypatch.setattr(
        obs,
        "opening_members",
        lambda *_: {"pools": {g: {"codes": OLD} for g in obs.GROUPS}},
    )

    def run(early):
        return obs.observe_session(
            tmp_path,
            tmp_path,
            DAY,
            PREV,
            early,
            "unused",
            clock=clock.now,
            sleep=clock.sleep,
            client=q,
        )

    run(True)
    d = tmp_path / DAY
    (d / "0932.json").write_bytes((d / "0927.json").read_bytes())
    assert run(True)["0932"]["error"] == "receipt_identity_mismatch"
    assert not run(False)["1517"]["complete"]
    close = json.loads((d / "1517.json").read_bytes())
    assert close["morning_receipt_errors"]["0932"] == "receipt_identity_mismatch"
    assert close["comparisons"]["jieli"]["0932"]["prior_date"] is None


def test_large_relay_pool_uses_supplier_order_and_links_each_score_to_its_code():
    clock = Clock("09:32:01")
    codes = [f"{i:06}.XSHE" for i in range(1, 90)]
    pool = {"status": "observed", "codes": codes}
    rank = obs.observe_relay_ranking(
        Quotes(clock), DAY, pool, clock.now() + timedelta(seconds=59), clock.now
    )
    assert rank["status"] == "observed" and rank["ordered_codes"] == codes[::-1]
    assert rank["stocks"] == [
        {"code": c, "jsjl": -12.5, "xcjw": int(c[:6]), "provider_trade_day": DAY}
        for c in codes[::-1]
    ]
    assert [s["kind"] for s in rank["reads"]] == ["sort:37", "stock_index", "stock_index"]


@pytest.mark.parametrize(
    "issue,expected",
    [
        ("duplicate", "incomplete_ranking"),
        ("wrong_stock", "score_identity_mismatch"),
        ("missing", "missing_scores"),
        ("stale", "score_date_mismatch"),
        ("conflict", "score_date_mismatch"),
        ("invalid_date", "invalid_score_date"),
        ("late", "late_response"),
        ("unavailable", "pool_unavailable"),
    ],
)
def test_incomplete_relay_observations_remain_gaps(issue, expected):
    clock = Clock("09:32:01")

    class Incomplete(Quotes):
        def sort_v2(self, codes, sort_id, date):
            if issue == "duplicate":
                return codes * 2
            return super().sort_v2(codes, sort_id, date)

        def get_xiao_cao_index_v2(self, day, codes):
            if issue == "late":
                clock.sleep(60)
            code = OLD[0] if issue == "wrong_stock" else codes[0]
            row = {"code": code, "jsjl": 0, "xcjw": None}
            if issue in ("stale", "conflict"):
                row["trade_date"] = PREV
            if issue == "conflict":
                row["tradeDate"] = DAY
            if issue == "invalid_date":
                row["tradeDate"] = "2026-14-31"
            return [row]

    pool = {"status": "read_error" if issue == "unavailable" else "observed", "codes": NEW}
    rank = obs.observe_relay_ranking(
        Incomplete(clock), DAY, pool, clock.now() + timedelta(seconds=59), clock.now
    )
    assert rank["status"] == expected
    if issue == "missing":
        assert rank["stocks"][0] == {
            "code": NEW[0], "jsjl": 0, "xcjw": None, "provider_trade_day": None,
        }
    else:
        assert rank["stocks"] == []


def test_low_absorption_observation_keeps_all_new_members_without_formal_qualification():
    clock = Clock('09:32:00')
    codes = [f'{i:06}.XSHE' for i in range(1, 84)]

    class Details:
        def __init__(self): self.calls = []
        def get_xiao_cao_index_v2(self, day, batch):
            self.calls.append(list(batch))
            return [{'code': c, 'cjs': 14.82, 'xcjw': 186.4, 'dwcjs': 0,
                     'isLow': 1, 'isBottom': 0, 'trade': 2.14, 'openPctChangeRate': -1.41,
                     'tradeTimestamp': '09:32:00:000', 'mode_state': 'COLD'} for c in reversed(batch)]
    client = Details()
    result = obs.observe_low_absorption(client, DAY, {'status': 'observed', 'codes': codes},
                                        clock.now() + timedelta(minutes=1), clock.now)
    assert result['status'] == 'observed' and result['authority'] == 0
    assert [s['code'] for s in result['stocks']] == codes
    assert [len(c) for c in client.calls] == [80, 3]
    assert all(s['dwcjs'] == 0 for s in result['stocks'])
    assert all(s['provider_trade_day'] is None for s in result['stocks'])
    assert all(read['response_rows'] for read in result['reads'])


@pytest.mark.parametrize('fault, status', [('missing', 'score_identity_mismatch'),
    ('duplicate', 'score_identity_mismatch'), ('date', 'score_date_mismatch'),
    ('late', 'late_response'), ('metric', 'missing_metrics')])
def test_low_absorption_failures_remain_explicit_without_inventing_candidates(fault, status):
    clock = Clock('09:32:00')
    class Details:
        def get_xiao_cao_index_v2(self, day, batch):
            rows = [{'code': c, 'cjs': 1, 'xcjw': 200, 'isLow': 1, 'isBottom': 0,
                     'trade': 2, 'openPctChangeRate': 0, 'tradeTimestamp': '09:32:00:000'} for c in batch]
            if fault == 'missing': return []
            if fault == 'duplicate': return rows * 2
            if fault == 'date': rows[0]['tradeDate'] = PREV
            if fault == 'metric': rows[0]['cjs'] = None
            if fault == 'late': clock.sleep(61)
            return rows
    result = obs.observe_low_absorption(Details(), DAY, {'status': 'observed', 'codes': NEW},
                                        clock.now() + timedelta(minutes=1), clock.now)
    assert result['status'] == status


@pytest.mark.parametrize('stamp, expected', [(None, 'missing'), ('bad', 'malformed'),
    ('29:32:00:000', 'malformed'), ('09:33:00:000', 'future')])
def test_low_absorption_quote_clock_gaps_are_not_complete_metrics(stamp, expected):
    clock = Clock('09:32:00')
    class Details:
        def get_xiao_cao_index_v2(self, day, batch):
            return [dict(code=NEW[0], cjs=1, xcjw=200, isLow=1, isBottom=0,
                         trade=2, openPctChangeRate=0, tradeTimestamp=stamp)]
    result = obs.observe_low_absorption(Details(), DAY, {'status': 'observed', 'codes': NEW},
                                        clock.now() + timedelta(minutes=1), clock.now)
    assert result['status'] == 'missing_quote_time'
    assert result['stocks'][0]['tradeTimestamp'] == stamp
    assert result['stocks'][0]['quote_time_status'] == expected
    assert result['stocks'][0]['provider_trade_day'] is None
    assert result['quote_time_gaps'] == [{'code': NEW[0], 'reason': expected}]
