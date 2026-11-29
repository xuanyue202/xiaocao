"""Daily research observations must reach the frozen weekly review, including gaps."""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest
from xiaocao.research import weekly_evidence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_entry_clock as clock_owner  # noqa: E402


@pytest.mark.parametrize("pause_failed", [False, True])
def test_daily_handoff_checks_real_sources_and_isolates_failure(tmp_path, monkeypatch, pause_failed):
    day = "2026-11-30"
    book = tmp_path / "output/research/entry_clock_forward"
    pause = tmp_path / weekly_evidence.PAUSE_OBSERVATIONS
    hold = tmp_path / weekly_evidence.HOLD_OBSERVATIONS
    carry = tmp_path / weekly_evidence.CARRY_OBSERVATIONS
    anchor = "a" * 64
    paths = [pause / "registration.json", pause / "days" / f"{day}.json",
             hold / "registration.json", hold / "closing" / f"{day}.json", hold / "calendar" / f"{day}.json",
             hold / "closing/2026-11-27.json", hold / "quotes" / day / "0930.json",
             hold / "quotes" / day / "0945.json", carry / "registration.json",
             carry / f"anchors/{anchor}.json", carry / "days" / f"{day}.json"]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"{}")
    (carry / "registration.json").write_text(json.dumps({"source_sha256": anchor}))
    monkeypatch.setattr(clock_owner.pause_carry, "observe", lambda *args: {})
    monkeypatch.setattr(clock_owner.pause_carry, "status", lambda *args: {"coverage_gaps": {}})
    monkeypatch.setattr(clock_owner, "BOOK", book)
    monkeypatch.setattr(clock_owner, "ROOT", tmp_path)
    monkeypatch.setattr(clock_owner.hold_exit, "run", lambda *a: {"families": {}, "gaps": []})
    def observe(*args):
        if pause_failed:
            raise ValueError("missing original")
    monkeypatch.setattr(clock_owner.pause_opportunities, "observe", observe)
    monkeypatch.setattr(clock_owner.pause_opportunities, "status", lambda r: {"coverage_gaps": {}})
    monkeypatch.setattr(clock_owner, "XiaocaoClient", lambda **kw: object())
    result = clock_owner.observe_pause_and_hold(day, [day], False, "unused")
    assert ("paper_pause" in result["errors"]) is pause_failed
    assert "app_hold" in result["studies"]

    dated = book / "risk_reviews" / f"{day}.json"
    assert json.loads(dated.read_bytes()) == result
    contents = {str(p.relative_to(tmp_path)): p.read_bytes() for p in [*paths, dated]}
    summary = weekly_evidence.observe_pause_and_hold(contents, dt.date.fromisoformat(day))
    assert summary["status"] == ("gap" if pause_failed else "captured")
    assert summary["studies"]["app_hold"] == result["studies"]["app_hold"]
    contents[str(paths[1].relative_to(tmp_path))] = b'{"changed":true}'
    assert weekly_evidence.observe_pause_and_hold(contents, dt.date.fromisoformat(day))["status"] == "gap"
    assert weekly_evidence.observe_pause_and_hold(contents, dt.date(2026, 12, 1))["status"] == "gap"

    if not pause_failed:
        contents[str(paths[1].relative_to(tmp_path))] = paths[1].read_bytes()
        # A late correction used by a cumulative report must also be frozen and hashed.
        correction = str((hold / "reconciled_closing/2026-11-27.json").relative_to(tmp_path))
        contents[correction] = b"{}"
        assert correction in weekly_evidence.observe_pause_and_hold(contents, dt.date.fromisoformat(day))["source_gaps"]
        del contents[correction]
        for path in (hold / "closing/2026-11-27.json", hold / "quotes" / day / "0945.json"):
            frozen = dict(contents)
            key = str(path.relative_to(tmp_path))
            forged = json.loads(dated.read_bytes())
            del forged["source_hashes"][key]
            frozen[str(dated.relative_to(tmp_path))] = json.dumps(forged).encode()
            del frozen[key]
            assert key in weekly_evidence.observe_pause_and_hold(frozen, dt.date.fromisoformat(day))["source_gaps"]


def test_status_keeps_existing_studies_when_new_registration_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(clock_owner, "ROOT", tmp_path)
    monkeypatch.setattr(clock_owner, "BOOK", tmp_path / "book")
    monkeypatch.setattr(clock_owner.pause_opportunities, "status", lambda *args: {"sessions": 7})
    result = clock_owner.risk_study_status(dt.datetime.fromisoformat("2026-11-29T19:00+08:00"))
    assert result["studies"] == {"paper_pause": {"sessions": 7}}
    assert set(result["errors"]) == {"historical_carry", "app_hold"}
