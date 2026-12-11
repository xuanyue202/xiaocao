import datetime as dt
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_day_limit_pair as pair
from xiaocao.research.weekly_evidence import DAY_PAIR, observe_day_pair

DAY, NEXT, CLOSED = "2026-11-30", "2026-12-01", "2026-11-27"
CODE = "603960.XSHG"
CAND = dict(code=CODE, up=12, down=8, limit=10, plan_id="p", plan_hash="a" * 64)
MORNING = {"status": "eligible", "candidate": CAND, "day": DAY}
REG = {"registered_at": "2026-11-28T16:00:00+08:00", "protocol": pair.PROTOCOL}


def prices(cheap):
    return {
        t: {"trade": 9.8 if t == cheap else 10.5, "vol": 100000} for t in pair.MINUTES
    }


def test_resting_order_later_cross_and_missing_path():
    a = pair.initial_accounts()
    points = prices("0955")
    for start in pair.STARTS:
        event = pair.day_fill(a[start + "/normal"], CAND, points, start, "normal", DAY)
        assert event["fill_minute"] == "0955" and event["shares"] == 100
    assert a["0931/normal"] == a["0946/normal"]
    points.pop("0940")
    with pytest.raises(ValueError, match="incomplete_DAY"):
        pair.day_fill(a["0946/normal"], CAND, points, "0946", "normal", DAY)


def test_overlap_t1_hash_bound_weekly_and_missing_session(tmp_path, monkeypatch):
    root = tmp_path / "day_limit_pair"
    root.mkdir()
    monkeypatch.setattr(pair, "source_points", lambda *args: prices("0935"))
    monkeypatch.setattr(
        pair, "close_guard", lambda _, c, d: {"code": c, "quote_at": d+"T15:00:00+08:00", "down": 8, "upper": 12, "bid_shares": 1e5}
    )

    def sealed(day):
        m = dict(
            MORNING,
            day=day,
            observed_at=pair.at(day, "0930").isoformat(),
            registration_sha256=pair.sha(pair.encode(REG)),
        )
        m["receipt_sha256"] = pair.sha(pair.encode(m))
        return m

    first = pair.close_session(root, tmp_path, DAY, [DAY], REG, sealed(DAY), None)
    assert (
        first["accounts"]["0931/normal"]["lots"]
        and not first["accounts"]["0946/normal"]["lots"]
    )
    assert first["effects"]["0946/normal"]["entry"]["status"] == "expired_unfilled"
    p = root / (DAY + ".close.json")
    p.write_bytes(pair.encode(first))
    second = pair.close_session(
        root, tmp_path, NEXT, [DAY, NEXT], REG, sealed(NEXT), None
    )
    assert all(not a["lots"] for a in second["accounts"].values())
    assert second["effects"]["0946/normal"]["entry"]["status"] == "prior_slot_occupied"
    q = root / (NEXT + ".close.json")
    q.write_bytes(pair.encode(second))
    contents = {
        DAY_PAIR + "registration.json": pair.encode(REG),
        DAY_PAIR + p.name: p.read_bytes(),
        DAY_PAIR + DAY + ".morning.json": pair.encode(sealed(DAY)),
        DAY_PAIR + NEXT + ".morning.json": pair.encode(sealed(NEXT)),
        DAY_PAIR + q.name: q.read_bytes(),
    }
    v = observe_day_pair(contents, dt.date.fromisoformat(NEXT))
    assert v["opportunities"] == 1 and v["difference_yuan"]["normal"] < 0
    contents[DAY_PAIR + p.name] += b" "
    assert (
        observe_day_pair(contents, dt.date.fromisoformat(NEXT))["status"] == "invalid"
    )
    missing = pair.close_session(
        root,
        tmp_path,
        "2026-12-03",
        [DAY, NEXT, "2026-12-02", "2026-12-03"],
        REG,
        {"status": "gap", "reason": "no_seal"},
        None,
    )
    assert missing["historical_gaps"] == ["2026-12-02", "2026-12-03"]


def test_natural_cutoff_does_not_create_early_evidence_on_late_retry(tmp_path):
    stamp = pair.at(DAY, "0940")
    pair.register(tmp_path, pair.at(CLOSED, "1500"))
    run = lambda: pair.run(
        tmp_path,
        tmp_path,
        DAY,
        [CLOSED, DAY],
        True,
        "unused",
        clock=lambda: stamp,
        sleep=lambda _: None,
    )
    initial = run()
    again = run()
    assert initial == again and initial["status"] == "gap"
    assert (
        json.loads(Path(initial["receipt"]).read_bytes())["reason"]
        == "pre0931_seal_missed"
    )


def test_invalid_retained_receipts_never_fund_a_new_day(tmp_path):
    record = dict(
        day=DAY,
        registration_sha256=pair.sha(pair.encode(REG)),
        status="gap",
        reason="missed",
        observed_at=pair.at(DAY, "0932").isoformat(),
    )
    record["receipt_sha256"] = pair.sha(pair.encode(record))
    assert pair.validated_morning(record, DAY, REG)["status"] == "gap"
    with pytest.raises(ValueError):
        pair.validated_morning(record, NEXT, REG)
    pair.register(tmp_path, pair.at(CLOSED, "1600"))
    folder = tmp_path / "day_limit_pair"
    (folder / (DAY + ".close.json")).write_text(
        json.dumps({"day": NEXT, "accounts": {}})
    )
    with pytest.raises(ValueError):
        pair.prior_account(folder, NEXT, REG)


def test_stale_week_blocks_reported_net_and_split_drawdown_pauses():
    first = pair.close_session(
        Path("/not-an-account-path"),
        Path("/not-an-account-path"),
        DAY,
        [DAY],
        REG,
        {"status": "gap", "reason": "missed"},
        None,
    )
    view = observe_day_pair(
        {
            DAY_PAIR + "registration.json": pair.encode(REG),
            DAY_PAIR + DAY + ".close.json": pair.encode(first),
        },
        dt.date.fromisoformat(NEXT),
    )
    assert not view["current"] and view["difference_yuan"]["stress"] is None
    risk = pair.split_risk(
        {"a": {"actual": {"status": "closed", "actual_realized_net": -286.09}}},
        {},
        None,
    )
    assert risk["paused"] and risk["nav_yuan"] == 2713.91


def test_sealed_leader_walks_down_fixed_live_order_with_no_close_inputs():
    from research_relay_walkdown import choose

    rows = [
        dict(code=c, codeName="股票", isPreSt=0, jsjl=20, xcjw=350)
        for c in ("000001.XSHE", "000002.XSHE", "000003.XSHE")
    ]
    points = {
        r["code"]: dict(open=10, trade=price, up=11, down=9, vol=100000, allowed=True)
        for r, price in zip(rows, (11, 10.5, 10.1))
    }
    for q in points.values():
        q.update(
            buyPrice1=q["trade"],
            buyVol1=10000,
            sellPrice1=0 if q["trade"] == 11 else q["trade"],
            sellVol1=0 if q["trade"] == 11 else 10000,
        )
    status, pick, trace = choose(rows, points.__getitem__)
    assert status == "selected" and pick["code"] == rows[2]["code"] and len(trace) == 3
    points[rows[0]["code"]]["trade"] = 10.9
    assert choose(rows, points.__getitem__)[:2] == ("first_not_sealed", None)


def test_live_fee_and_missing_exposure_stop_risk():
    actual = dict(
        status="closed",
        bought=100,
        sold=100,
        code=CODE,
        actual_realized_net=None,
        buy_gross=2000,
        sell_gross=1720,
        buy_cost_to_date=8,
        sell_cost_to_date=0.172,
    )
    assert pair.split_risk({"a": {"actual": actual}}, {}, None)["paused"]
    previous = {
        "split_trials": {
            "a": {"actual": dict(status="open_or_reconciling", bought=100, sold=0)}
        }
    }
    actual.update(sell_gross=2000)
    risk = pair.split_risk(
        {"a": {"actual": actual}}, {}, previous, ["2026-12-01"], "2026-12-02"
    )
    assert risk["paused"] and risk["missing_exposed_dates"] == ["2026-12-01"]


def test_limit_trade_with_an_offer_keeps_cash():
    from research_relay_walkdown import choose

    row = dict(code=CODE, codeName="股票", isPreSt=0, jsjl=8, xcjw=350)
    quote = dict(
        open=10,
        trade=11,
        up=11,
        down=9,
        allowed=True,
        vol=40000,
        buyPrice1=11,
        buyVol1=3000,
        sellPrice1=11,
        sellVol1=200,
    )
    assert choose([row], lambda _: quote)[0] == "first_not_sealed"


def test_observed_relay_cash_matches_executable_ask_and_one_visible_lot(
    tmp_path, monkeypatch
):
    from research_relay_walkdown import close
    import research_relay_walkdown as walk

    folder = tmp_path / "day_limit_pair"
    folder.mkdir()
    decision = dict(
        day=DAY,
        protocol=walk.PROTOCOL["id"],
        status="selected",
        observed_at=pair.at(DAY, "0945").isoformat(),
        rank_sha256="a" * 64,
        candidate=dict(code=CODE, cap=10.5, up=12, down=8),
    )
    decision["sha256"] = pair.sha(pair.encode(decision))
    (folder / (DAY + ".relay-decision.json")).write_bytes(pair.encode(decision))
    rec = dict(
        day=DAY,
        protocol=walk.PROTOCOL["id"],
        status="selected",
        decision=decision,
        observed_at=pair.at(DAY, "0946").isoformat(),
        point=dict(trade=9.8, vol=1e7, ask_price=10, ask_shares=100),
    )
    rec["sha256"] = pair.sha(pair.encode(rec))
    (folder / (DAY + ".relay-entry.json")).write_bytes(pair.encode(rec))
    monkeypatch.setattr(walk, "ranked", lambda *a: ([], "a" * 64))
    b = close(folder, DAY, None, {CODE: {"trade": 10, "vol": 10000}}, {})
    event = b["effects"]["normal"]["entry"]
    assert event["shares"] == 100 and event["price"] == 10.01


@pytest.mark.app_simulation
def test_separate_actual_child_savings_and_late_fee_proof(tmp_path, monkeypatch):
    from tests.test_entry_clock_app_pilot import ordinary, split, T

    p = ordinary()
    state = tmp_path / "book_b_live_execution"
    pair.pilot.enable(state, T)
    early = split(state, [p])[0]
    doc, _, _ = pair.pilot.load_assignment(state, DAY)
    candidate = dict(
        CAND, code=early.code, plan_hash=early.plan_hash, assignment=doc["sha256"]
    )
    actual = dict(
        status="closed",
        bought=100,
        sold=100,
        buy_gross=960,
        buy_actual_fee=None,
        actual_realized_net=None,
    )
    from xiaocao.research import split_evidence

    monkeypatch.setattr(split_evidence, "collect", lambda *a: {"sample": "test"})
    monkeypatch.setattr(split_evidence, "verify", lambda *a: None)
    monkeypatch.setattr(pair, "actual_child", lambda *a: dict(actual))
    trials = pair.observe_splits(
        tmp_path,
        tmp_path,
        DAY,
        None,
        candidate,
        {early.code: prices("0935")},
        {early.code: {"trade": 10, "vol": 10000}},
        {},
    )
    item = trials[DAY]
    assert (
        item["estimated_entry_saving_yuan"]["normal"] > 0
        and item["entry_saving_yuan"]["normal"] is None
    )
    assert item["net_difference_yuan"]["normal"] is None
    actual.update(buy_actual_fee=1.5, actual_realized_net=120)
    later = pair.observe_splits(
        tmp_path,
        tmp_path,
        NEXT,
        {"split_trials": trials},
        None,
        {},
        {early.code: {"trade": 10, "vol": 100000}},
        {early.code: {"code": early.code, "quote_at": NEXT+"T15:00:00+08:00", "down": 8, "upper": 12, "bid_shares": 1000}},
    )
    assert later[DAY]["entry_saving_yuan"]["normal"] == round(
        item["entries"]["normal"]["basis"] / 100 - 961.5, 2
    )
    assert later[DAY]["net_difference_yuan"]["normal"] == round(
        120 - later[DAY]["arms"]["normal"]["realized"] / 100, 2
    )

    after_gap = "2026-12-02"
    delayed = pair.observe_splits(
        tmp_path, tmp_path, after_gap, {"split_trials": trials}, None, {},
        {early.code: {"trade": 10, "vol": 100000}},
        {early.code: {"code": early.code, "quote_at": after_gap+"T15:00:00+08:00",
                      "down": 8, "upper": 12, "bid_shares": 1000}}, missing=[NEXT])
    assert not delayed[DAY]["arms"]["normal"]["lots"]
    assert delayed[DAY]["exit_gaps"]["normal"] == [NEXT]
    assert delayed[DAY]["net_difference_yuan"]["normal"] is None


def freeze_split_source(folder, name, raw):
    path = folder / pair.sha(raw)
    path.write_bytes(raw)
    return {"path": name, "snapshot_path": str(path)}


def frozen_rights(folder):
    from xiaocao.research.weekly_evidence import SPLIT_PILOT
    raw = pair.encode({"enabled_at": REG["registered_at"], "scope": pair.pilot.AUTH})
    return freeze_split_source(folder, SPLIT_PILOT + "authorization.json", raw)


@pytest.mark.app_simulation
@pytest.mark.parametrize("missing_exit,reported,accepted", [
    (True, None, True),
    (True, 82.13, False),
    (False, 82.13, True),
    (False, None, False),
    (False, 999, False),
])
def test_weekly_split_retains_missing_exit_without_accepting_a_net_result(
    monkeypatch, missing_exit, reported, accepted
):
    from xiaocao.research import split_evidence

    # Source/claim verification is covered independently; exercise the weekly
    # cash comparison after a later sale has left no shares, but an earlier
    # eligible exit was never observed.
    monkeypatch.setattr(split_evidence, "verify", lambda *args: None)
    assignment = "a" * 64
    source = pair.encode({"assignment": {"sha256": assignment}})
    source_hash = pair.sha(source)
    trial = {
        "child_id": "child", "assignment": assignment,
        "source_sha256": source_hash, "actual": {"status": "no_submit"},
        "entries": {cost: {"status": "model_buy", "basis": 100000, "shares": 100}
                    for cost in pair.COSTS},
        "arms": {cost: {"lots": [], "realized": -8213} for cost in pair.COSTS},
        "exit_gaps": {cost: [NEXT] if missing_exit else [] for cost in pair.COSTS},
        "entry_saving_yuan": {cost: None for cost in pair.COSTS},
        "estimated_entry_saving_yuan": {cost: None for cost in pair.COSTS},
        "net_difference_yuan": {cost: reported for cost in pair.COSTS},
    }
    asof = "2026-12-02"
    close = {
        "day": asof, "protocol": "app-day-limit-pair-v1", "prior_sha256": None,
        "registration_sha256": pair.sha(pair.encode(REG)), "morning": {"status": "gap"},
        "effects": {"0931/normal": {"entry": {"status": "expired_unfilled"}}},
        "accounts": pair.initial_accounts(), "net_yuan": {key: 0 for key in pair.initial_accounts()},
        "historical_gaps": [NEXT], "split_trials": {DAY: trial},
    }
    close["receipt_sha256"] = pair.sha(pair.encode(close))
    contents = {
        DAY_PAIR + "registration.json": pair.encode(REG),
        DAY_PAIR + asof + ".close.json": pair.encode(close),
        DAY_PAIR + "split_evidence/" + source_hash + ".json": source,
    }
    view = observe_day_pair(contents, dt.date.fromisoformat(asof))
    assert view["status"] == "observed"
    result = view["split_trials"][DAY]
    if accepted:
        assert result["actual"]["status"] == "no_submit"
        assert result["net_difference_yuan"] == {cost: reported for cost in pair.COSTS}
        assert result["exit_gaps"] == trial["exit_gaps"]
    else:
        assert result["actual"] == {"status": "gap", "reason": "split_difference_mismatch"}
        assert result["net_difference_yuan"] is None


def test_weekly_day_pair_rebuilds_evidence_and_requires_both_dispositions(tmp_path):
    from xiaocao.research.weekly_evidence import day_pair_follow_up

    assert day_pair_follow_up({"date": CLOSED}) is None
    stamp = dt.date(2026, 11, 29)
    raw = pair.encode(REG)
    digest = pair.sha(raw)
    registered = tmp_path / digest
    registered.write_bytes(raw)
    source = DAY_PAIR + "registration.json"
    view = observe_day_pair({source: raw}, stamp)
    response = dict(disposition="continue_shadow", source_sha256=digest, owner="weekly research",
                    reason="await first session", next_review="2026-12-04")
    plan = {
        "date": stamp.isoformat(),
        "data_evidence_review": {"as_of": stamp.isoformat(), "day_limit_pair": view,
                                 "input_manifest": {"sha256": "f" * 64,
                                                    "files": [frozen_rights(tmp_path), {"path": source, "snapshot_path": str(registered)}]}},
        "entry_cycle_responses": {"app_split": response},
    }
    with pytest.raises(ValueError, match="relay_walkdown"):
        day_pair_follow_up(plan)
    relay = dict(response)
    plan["entry_cycle_responses"]["relay_walkdown"] = relay
    state = day_pair_follow_up(plan)
    assert state["status"] == "registered" and state["observed_assignments"] is None
    relay["source_sha256"] = "1" * 64
    with pytest.raises(ValueError, match="source_sha256"):
        day_pair_follow_up(plan)
    relay.update(response, next_review=plan["date"])
    with pytest.raises(ValueError, match="future"):
        day_pair_follow_up(plan)
    relay.update(response)
    plan["data_evidence_review"]["day_limit_pair"] = {"status": "not_observed"}
    with pytest.raises(ValueError, match="frozen originals"):
        day_pair_follow_up(plan)
    plan["data_evidence_review"]["input_manifest"]["files"] = []
    for item in (response, relay):
        item.update(disposition="reconcile_evidence", source_sha256="f" * 64)
    assert day_pair_follow_up(plan)["status"] == "not_observed"
    relay["disposition"] = "refer_bounded_pilot"
    with pytest.raises(ValueError, match="relay_walkdown"):
        day_pair_follow_up(plan)


@pytest.mark.parametrize("assigned,reported,paused,stop", [
    (9, 9, False, False), (10, 9, False, True), (1, 1, True, True)])
def test_weekly_split_stops_without_stopping_independent_walkdown(tmp_path, monkeypatch, assigned, reported, paused, stop):
    from xiaocao.research import weekly_evidence as weekly

    start = dt.date.fromisoformat(DAY)
    dates = [(start + dt.timedelta(days=i)).isoformat() for i in range(14)
             if (start + dt.timedelta(days=i)).weekday() < 5]
    asof = dates[-1]
    files = [frozen_rights(tmp_path)]
    trials = {}
    from tests.test_entry_clock_app_pilot import ordinary
    from dataclasses import replace
    for d in [*dates[:assigned], "2026-12-14"]:
        start_at = pair.at(d, "0926")
        original = replace(ordinary(), trade_date=d, plan_id=f"book-b:{d}:000001.XSHE:BUY",
                           created_at=start_at, recovery_deadline=start_at+dt.timedelta(minutes=9))
        early = replace(original, shares=original.shares-100)
        doc = {"day": d, "sealed_at": d + "T09:26:10+08:00", "scope": pair.pilot.AUTH,
               "paired_cash_yuan": 3000, "child_id": early.plan_id + pair.pilot.TAG,
               "original": pair.pilot.capsule(original), "early": pair.pilot.capsule(early)}
        doc["sha256"] = pair.sha(pair.encode(doc))
        files.append(freeze_split_source(tmp_path, weekly.SPLIT_PILOT + "assignments/" + d + ".json", pair.encode(doc)))
        if d in dates[:reported]:
            trials[d] = {"actual": {"status": "no_submit"}, "assignment": doc["sha256"],
                         "shadow_entries": {"normal": "expired_unfilled", "stress": "expired_unfilled"},
                         "net_difference_yuan": {"normal": 0, "stress": 0}}
    view = {"status": "observed", "day": dates[reported-1], "source_sha256": "a" * 64, "current": True,
            "split_risk": {"paused": paused, "max_drawdown_yuan": 0, "peak_yuan": 3000,
                           "nav_yuan": 3000, "budget_yuan": 286.09}, "historical_gaps": [],
            "split_trials": trials, "relay_walkdown": {"gaps": [], "net_yuan": {"normal": 0, "stress": 0}}}
    monkeypatch.setattr(weekly, "observe_day_pair", lambda *_: view)
    reply = dict(disposition="continue_shadow", source_sha256=view["source_sha256"],
                 owner="weekly research", reason="audit eligible and skipped opportunities", next_review="2026-12-18")
    plan = {"date": asof, "data_evidence_review": {"as_of": asof, "day_limit_pair": view,
                                                   "input_manifest": {"sha256": "f"*64, "files": files}},
            "entry_cycle_responses": {"app_split": dict(reply), "relay_walkdown": dict(reply)}}
    if stop:
        with pytest.raises(ValueError, match="app_split"):
            weekly.day_pair_follow_up(plan)
        plan["entry_cycle_responses"]["app_split"]["disposition"] = "hold_pilot"
    state = weekly.day_pair_follow_up(plan)
    assert state["observed_assignments"] == assigned and state["assignments_in_close"] == reported
    if assigned > reported:
        assert dates[reported] in state["split_inventory"]["coverage_gaps"]
    assert state["responses"]["relay_walkdown"]["disposition"] == "continue_shadow"
    if not stop:
        view["split_risk"]["max_drawdown_yuan"] = None
        with pytest.raises(ValueError, match="app_split"):
            weekly.day_pair_follow_up(plan)
        plan["entry_cycle_responses"]["app_split"]["disposition"] = "reconcile_evidence"
        assert weekly.day_pair_follow_up(plan)["split_inventory"]["coverage_gaps"]["risk"]
        files.append(freeze_split_source(tmp_path, weekly.SPLIT_PILOT + "pause", b"manual hold"))
        with pytest.raises(ValueError, match="app_split"):
            weekly.day_pair_follow_up(plan)
        plan["entry_cycle_responses"]["app_split"]["disposition"] = "hold_pilot"
    view["relay_walkdown"]["gaps"] = [DAY]
    with pytest.raises(ValueError, match="relay_walkdown"):
        weekly.day_pair_follow_up(plan)


@pytest.mark.parametrize("actual,shadow,net,expected", [
    ({"status":"closed","bought":100,"sold":100,"sell_actual_fee":None,"buy_actual_fee":1,"actual_realized_net":None},
     "model_buy", None, "settled_quantity_actual_fees_or_net_missing"),
    ({"status":"no_submit"}, "gap", None, "0931/normal:gap"),
    ({"status":"no_submit"}, None, None, "0931/normal:missing"),
    ({"status":"open_or_reconciling"}, "expired_unfilled", None, "open_or_reconciling"),
    ({"status":"no_submit"}, "model_buy", None, "paired_net_unsettled"),
    ({"status":"no_submit"}, "expired_unfilled", 0, None),
    ({"status":"closed","bought":0,"sold":0}, "expired_unfilled", 0, None),
    ({"status":"closed","bought":100,"sold":100,"sell_actual_fee":1,"buy_actual_fee":1,"actual_realized_net":6},
     "model_buy", 1, None),
])
def test_split_review_retains_real_fees_unsettled_lots_and_shadow_gaps(actual, shadow, net, expected):
    from xiaocao.research.weekly_evidence import _split_review_gaps
    trial = {"actual":actual, "shadow_entries":{c:shadow for c in pair.COSTS},
             "net_difference_yuan":{c:net for c in pair.COSTS}}
    reasons = _split_review_gaps(trial)
    if expected:
        assert any(expected in reason for reason in reasons)
    else:
        assert reasons == []


def test_legacy_sale_quotes_do_not_change_forward_cash_or_create_orders(tmp_path, monkeypatch):
    root = tmp_path / "day_limit_pair"
    root.mkdir()
    quotes = []

    def closing_tape(client, code, day):
        quotes.append(code)
        if code == "300829.XSHE":
            raise ValueError("unavailable_close")
        return {"1500": {"trade": 20.5, "vol": 100_000}}

    monkeypatch.setattr(pair, "source_points", closing_tape)
    monkeypatch.setattr(pair, "close_guard", lambda _, c, d: {"code": c, "quote_at": d+"T15:00:00+08:00", "down": 18, "upper": 23, "bid_shares": 10000})
    morning = {"day": DAY, "status": "no_candidate"}
    result = pair.close_session(root, tmp_path, DAY, [DAY], REG, morning, None)
    assert sorted(quotes) == ["300829.XSHE", "603960.XSHG"]
    historical = result["historical_20261127"]["quote_evidence"]
    assert historical["source_errors"] == {"300829.XSHE": "unavailable_close"}
    assert historical["close"]["603960.XSHG"]["vol"] == 100_000
    assert result["observed_points"] == {} and result["session_gaps"] == []
    assert all(net == 0 for net in result["net_yuan"].values())
    assert all(not account["lots"] for account in result["accounts"].values())
    assert result["original_app_readback"] is None and not result["split_trials"]


@pytest.mark.parametrize("price, volume", [(True, 100), (10, False), (10, "1.5"), ("nan", 2)])
def test_invalid_minute_values_are_not_zero_fill_evidence(price, volume):
    from research_forward_quotes import bar
    code = "600001.XSHG"

    class Client:
        def minute_line(self, *args, **kwargs):
            return [dict(code=code, tradeDate=DAY.replace("-", ""), tradeTime="0931", trade=price, vol=volume)]

    assert bar(Client(), code, DAY, "0931") is None
    with pytest.raises(ValueError, match="invalid_minute"):
        pair.source_points(Client(), code, DAY)
