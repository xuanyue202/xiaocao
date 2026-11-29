import datetime as dt
import json

import pytest

from xiaocao.live import morning_bundle
from xiaocao.research import breakout_coverage, weekly_evidence

DAY = "2026-11-30"
MODE = "标杆短线起爆"


def stock(code, mode, eligible, k=None, p=None, obs=None):
    row = {"date": DAY, "book": "B", "is_live": True, "code": code, "mode": mode,
           "mode_trade_eligible": eligible, "mode_exec_star": False, "k_score": k, "p_score": p}
    if obs is not None:
        row["breakout_rank_observation"] = dict(zip(("eligible_count", "k_count", "p_count", "within_mode_rank"), obs))
    return row


def publish(root, rows, monkeypatch, clock="09:25"):
    monkeypatch.setenv("CODEX_AUTOMATION_ID", "xiaocao-daily-morning")
    monkeypatch.setenv("CODEX_THREAD_ID", "weekly-observer-source")
    monkeypatch.setattr(morning_bundle, "_stamp", lambda: f"{DAY}T{clock}:00+08:00")
    live = root / "output/live"
    live.mkdir(parents=True)
    (live / "book_t_v2_trading_calendar.json").write_text(json.dumps({
        "source": "p-xcapi", "open_dates": ["2026-11-27", DAY], "as_of": DAY}))
    snapshot = b"".join((json.dumps(r) + "\n").encode() for r in rows)
    morning_bundle.publish_captured_batch(live, DAY, snapshot=snapshot, strategy_sha="a" * 40,
                                          source_readiness={"completeness": "observed_responses"}, timing={})
    return live


def test_weekly_uses_bound_original_and_all_mode_denominators(tmp_path, monkeypatch):
    rows = [stock("301000.XSHE", MODE, True, k=0, obs=(3, 1, 1, 2)),
            stock("301001.XSHE", MODE, True, obs=(3, 1, 1, 1)),
            stock("830001.BJSE", MODE, True, k=1, obs=(3, 1, 1, None)),
            stock("600000.XSHG", "other", True, p=0)]
    rows[0]["mode_exec_star"] = True
    publish(tmp_path, rows, monkeypatch, clock="09:32")
    report = weekly_evidence.build_weekly_evidence(tmp_path, as_of=dt.date.fromisoformat(DAY))
    daily, = report["breakout_rank_coverage"]["sessions"]
    assert daily["calendar_proved"] and daily["status"] == "observed"
    assert daily["eligible_count"] == 3 and daily["k_count"] == daily["p_count"] == 1
    assert daily["producer_stars"] == ["301000.XSHE"] and daily["neutral_order"] == ["301001.XSHE", "301000.XSHE"]
    assert daily["published_by_0931"] is False and daily["published_by_0946"] is True
    assert any("301001.XSHE" in line for line in weekly_evidence.render_weekly_evidence(report))


@pytest.mark.parametrize(("rows", "status"), [
    ([], "zero_mode_candidates"),
    ([stock("600000.XSHG", "other", True)], "zero_mode_candidates"),
    ([stock("301000.XSHE", MODE, False, obs=(0, 0, 0, None))], "zero_mode_eligible"),
    ([stock("301000.XSHE", MODE, False)], "rank_observation_gap"),
    ([stock("301000.XSHE", MODE, True, obs=(1, 1, 0, 1))], "rank_observation_gap"),
    ([stock("301000.XSHE", MODE, True, obs=(1, 0, 0, 5))], "rank_observation_gap"),
])
def test_zero_and_unknown_have_different_denominators(tmp_path, monkeypatch, rows, status):
    publish(tmp_path, rows, monkeypatch)
    report = weekly_evidence.build_weekly_evidence(tmp_path, as_of=dt.date.fromisoformat(DAY))
    assert report["breakout_rank_coverage"]["sessions"][0]["status"] == status


def test_mismatched_checkpoint_stale_calendar_and_missing_ready(tmp_path, monkeypatch):
    live = publish(tmp_path, [stock("301000.XSHE", MODE, False, obs=(0, 0, 0, None))], monkeypatch)
    (live / f"morning_bundle_ready_{DAY}.json").unlink()
    report = weekly_evidence.build_weekly_evidence(tmp_path, as_of=dt.date(2026, 12, 1))
    monday, tuesday = report["breakout_rank_coverage"]["sessions"]
    assert monday["status"] == "zero_mode_eligible" and monday["published_by_0931"] is None
    assert tuesday["calendar_proved"] is False and tuesday["status"] == "original_gap"
    path, = live.glob("morning_bundles/*/*/checkpoint.json")
    path.write_bytes(path.read_bytes() + b" ")
    report = weekly_evidence.build_weekly_evidence(tmp_path, as_of=dt.date.fromisoformat(DAY))
    assert report["breakout_rank_coverage"]["sessions"][0]["reason"] == "checkpoint_checksum"


def test_closed_session_after_last_calendar_date_and_missing_calendar():
    day = dt.date(2026, 12, 1)
    holiday = {"day": day.isoformat(), "exchange": "SSE", "last_open": DAY,
               "closed_rows": [{"calDate": "20261201", "isOpen": 0}]}
    contents = {"output/research/entry_clock_forward/closed_sessions/2026-12-01.json": json.dumps(holiday).encode(),
                breakout_coverage.CALENDAR: json.dumps({"source": "p-xcapi", "open_dates": [DAY], "as_of": DAY}).encode()}
    proved = breakout_coverage.weekly(contents, day, weekly_evidence._forward_current)
    assert [d["day"] for d in proved["sessions"]] == [DAY]
    missing = breakout_coverage.weekly({}, day, weekly_evidence._forward_current)
    assert missing["status"] == "gap" and all(not d["calendar_proved"] for d in missing["sessions"])
