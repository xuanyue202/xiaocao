import hashlib
import json

from scripts import research_broken_high_panel as study


def original(tmp_path, monkeypatch, items):
    day = "2026-11-27"
    live = tmp_path / "output/live"
    folder = live / "morning_sources/normalized"
    folder.mkdir(parents=True)
    raw = json.dumps(items).encode()
    digest = hashlib.sha256(raw).hexdigest()
    path = folder / (digest + ".json")
    path.write_bytes(raw)
    receipt = {"source": "stock_index", "requested_date": day, "status": "populated", "missing_codes": [],
               "observed_at": day + "T09:25:20+08:00", "completed_at": day + "T09:25:22+08:00",
               "requested_codes": [i["code"] for i in items], "row_count": len(items),
               "response_path": str(path), "response_sha256": digest}
    capture = {"captured_at": day + "T09:26:00+08:00",
               "source_readiness": {"trade_date": day, "sources": [receipt]}}
    monkeypatch.setattr(study, "_checkpoint", lambda *_: ({"capture": capture}, "original"))
    return live, receipt, capture


def stock(code, boards, opening):
    return {"code": code, "ylimitupdays": boards, "openPctChangeRate": opening, "trade": 10,
            "isPreSt": 0, "tradeTimestamp": "09:25:20:000", "codeName": "股票"}


def test_panel_accepts_only_original_bound_batches(tmp_path, monkeypatch):
    a, b = "000001.XSHE", "000002.XSHE"
    live, source, capture = original(tmp_path, monkeypatch, [stock(a, 2, 0), stock(b, 0, None)])
    day = "2026-11-27"
    observed = study.panel(live, day)
    assert observed["status"] == "observed" and observed["rows"][a]["opening_pct"] == 0
    assert observed["rows"][b]["opening_pct"] is None
    source["completed_at"] = capture["captured_at"] = day + "T09:29:59+08:00"
    assert study.panel(live, day)["status"] == "observed"
    source["completed_at"] = capture["captured_at"] = day + "T09:30:00+08:00"
    assert study.panel(live, day)["status"] == "gap"
    capture["captured_at"] = day + "T09:26:00+08:00"
    source["completed_at"] = day + "T09:25:22+08:00"
    source["requested_codes"] = [a, "000007.XSHE"]
    assert study.panel(live, day)["status"] == "gap"
    source["requested_codes"] = [a, b]
    (live / "morning_sources/normalized" / (source["response_sha256"] + ".json")).write_text("[]")
    assert study.panel(live, day)["status"] == "gap"


def test_fallen_names_stay_in_prior_denominator_and_no_missing_zero():
    def panel(day, values):
        return {"date": day, "status": "observed", "rows": {c: {"code": c, "prior_boards": h, "opening_pct": p}
                                                              for c, h, p in values}}
    first = panel("prior", [("a", 2, 1), ("b", 5, 2), ("c", 2, 3), ("d", 1, 4)])
    second = panel("today", [("a", 0, -2), ("b", 6, 1), ("d", 1, 0)])
    study_day = study.compare(first, second)
    assert not study_day["complete_pair_within_observed_panels"]
    assert study_day["lost_or_inconsistent"] == ["c"] and [r["code"] for r in study_day["still_multi_board"]["members"]] == ["b"]
    assert study_day["broken_proxy"]["observed_median_opening_pct"] == -2
    assert study_day["first_board"]["observed_median_opening_pct"] == 0
    second["rows"]["c"] = {"code": "c", "prior_boards": 0, "opening_pct": None}
    assert not study.compare(first, second)["complete_pair_within_observed_panels"]
    second["rows"]["c"]["opening_pct"] = 2
    assert study.compare(first, second)["complete_pair_within_observed_panels"]
    absent = study.compare(panel("prior", []), second)
    assert absent["broken_proxy"]["observed_median_opening_pct"] is None
    assert not absent["complete_pair_within_observed_panels"]


def test_malformed_symbol_stays_a_source_gap(tmp_path, monkeypatch):
    live, _, _ = original(tmp_path, monkeypatch, [stock(None, 0, 1)])
    assert study.panel(live, "2026-11-27")["status"] == "gap"


def test_exchange_calendar_carries_across_weekend_and_keeps_missing_session(tmp_path, monkeypatch):
    days = ["2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]
    (tmp_path / "book_t_v2_trading_calendar.json").write_text(json.dumps({
        "source": "p-xcapi", "open_dates": days, "as_of": days[-1]}))
    monkeypatch.setattr(study, "panel", lambda live, day: {"date": day, "status": "gap"}
                        if day == "2026-11-30" else {"date": day, "status": "observed", "rows": {}})
    run = study.build(tmp_path, "2026-12-02")
    assert run["family"] == "natural" and run["calendar_gap"]["last_published_session"] == days[-1]
    assert [(v["previous_session"], v["day"], v["status"]) for v in run["comparisons"]] == [
        ("2026-11-27", "2026-11-30", "source_gap"), ("2026-11-30", "2026-12-01", "source_gap")]


def test_next_week_preserves_original_days_and_exposes_calendar_revision(tmp_path, monkeypatch):
    calendar_path = tmp_path / "book_t_v2_trading_calendar.json"
    dates = ["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"]

    def calendar(days):
        calendar_path.write_text(json.dumps({"source": "p-xcapi", "open_dates": days, "as_of": days[-1]}))

    tag = {}
    monkeypatch.setattr(study, "panel", lambda live, day: {"date": day, "status": "observed",
                        "rows": {}, "checkpoint_sha256": tag.get(day, day)})
    calendar(dates)
    natural = tmp_path / "natural"
    natural.mkdir()
    first = study.build(tmp_path, dates[2])
    archive = natural / (dates[2] + ".json")
    locked_bytes = json.dumps(first).encode()
    archive.write_bytes(locked_bytes)
    calendar([dates[0], dates[2], dates[3]])
    revised = study.preserve_natural_prefix(study.build(tmp_path, dates[3]), natural)
    assert revised["calendar_gap"]["last_verified_session"] == dates[2]
    assert revised["calendar"] == first["calendar"] and revised["comparisons"] == first["comparisons"]
    assert revised["previous_receipt"]["sha256"] == hashlib.sha256(locked_bytes).hexdigest()
    calendar(dates)
    tag[dates[2]] = "corrected source"
    changed = study.preserve_natural_prefix(study.build(tmp_path, dates[3]), natural)
    assert changed["calendar_gap"] is None and changed["prior_source_conflicts"] == [dates[2]]
    assert changed["sources"][dates[2]] == first["sources"][dates[2]]
    assert changed["comparisons"][:-1] == first["comparisons"]
    assert changed["comparisons"][-1]["status"] == "source_gap"
    assert archive.read_bytes() == locked_bytes
