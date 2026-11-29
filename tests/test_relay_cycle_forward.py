import copy
import datetime as dt
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_relay_cycle as run
import research_entry_clock as clock_runner
import research_forward_review as reports
from xiaocao.research.entry_clock import new_accounts
from xiaocao.research.pool_observation import encoded
from xiaocao.research.relay_cycle import INDEX, cohorts, initial
from xiaocao.research.weekly_evidence import observe_entry_cycle

DAY = "2026-11-30"
NEXT = "2026-12-01"
PREV = "2026-11-27"
TARGET, LOW, HIGH = "000889.XSHE", "002815.XSHE", "603960.XSHG"


class Clock:
    def __init__(self, day, minute):
        self.value = run.at(day, minute)

    def now(self):
        return self.value

    def sleep(self, n):
        self.value += dt.timedelta(seconds=n)


class Quotes:
    def __init__(self, clock):
        self.clock = clock

    def minute_line(self, code, trade_date, count, code_type=0):
        assert code != INDEX or code_type == 1
        change = {INDEX: -0.03, LOW: 0.02, HIGH: -0.02, TARGET: 0.01}[code]
        return [
            {
                "code": code,
                "tradeDate": trade_date,
                "tradeTime": m,
                "trade": p,
                "vol": 1_000_000,
            }
            for m, p in [
                ("0930", 10),
                ("0943", 10 * (1 + change)),
                ("0946", 10.05),
                ("1500", 11.5),
            ]
        ]

    def second_line_detail_info(self, c):
        t = self.clock.now()
        return {
            c: dict(
                code=c,
                tradeDate=t.strftime("%Y%m%d"),
                tradeTimestamp=t.strftime("%H:%M:%S") if t.hour < 15 else "15:00:00",
                tradeStatus="T",
                downPrice=9,
                upPrice=12,
                trade=10.05,
                buyVol1=500000,
            )
        }


def original(*_):
    return {
        "checkpoint": "abc",
        "universe": {"frozen_count": 1, "frozen_state_counts": {"COLD": 1}},
    }


def receipt(book):
    d = book / "pool_observations" / DAY
    d.mkdir(parents=True)
    ordered = [TARGET, LOW, HIGH]
    record = {
        "day": DAY,
        "slot": "0932",
        "opening": {"checkpoint_sha256": "abc"},
        "current": {
            g: {
                "group": g,
                "requested_day": DAY,
                "status": "observed",
                "codes": ordered,
            }
            for g in ("jieli", "dixi", "qibao")
        },
        "relay_ranking": {
            "requested_day": DAY,
            "sort_id": 37,
            "status": "observed",
            "ordered_codes": ordered,
            "reads": [
                {
                    "kind": k,
                    "started_at": run.at(DAY, "0932").isoformat(),
                    "completed_at": run.at(DAY, "0932").isoformat(),
                }
                for k in ("sort:37", "stock_index")
            ],
            "stocks": [
                {
                    "code": c,
                    "xcjw": 310 if i != 1 else 220,
                    "jsjl": 20 - i,
                    "isPreSt": 0,
                    "ylimitupdays": 1 if i < 2 else 3,
                }
                for i, c in enumerate(ordered)
            ],
        },
    }
    record["receipt_sha256"] = run.sha(encoded(record))
    f = d / "0932.json"
    f.write_bytes(encoded(record))
    return record


def test_rotation_trade_separate_from_index_and_cash_finishes_at_t1_once(tmp_path):
    receipt(tmp_path)
    state = initial(run.at(PREV, "1517").isoformat())
    clock = Clock(DAY, "0917")
    q = Quotes(clock)

    def morning():
        run.morning(
            state,
            DAY,
            PREV,
            tmp_path,
            q,
            original,
            lambda: None,
            clock.now,
            clock.sleep,
        )

    morning()
    morning()
    decision = state["days"][DAY]["decision"]
    assert decision["low"] == [LOW] and decision["high"] == [HIGH]
    assert decision["factors"]["gates"] == {
        "rank": True,
        "cash": False,
        "index": False,
        "rotation": True,
    }
    for d in (DAY, NEXT, NEXT):
        clock.value = run.at(d, "1517")
        if d == NEXT:
            state["days"].setdefault(
                d,
                {
                    "decision": {"status": "slot_occupied"},
                    "entry": {"status": "skipped"},
                },
            )
        run.closing(state, d, q, lambda: None, clock.now, clock.sleep)
        if d == DAY:
            assert (
                "paired_pnl" not in state["days"][DAY]
                and state["accounts"]["rotation/normal"]["lots"]
            )
    v = state["days"][DAY]["paired_pnl"]
    assert v["cash/normal"] == v["index/normal"] == 0
    assert 0 < v["rotation/stress"] < v["rotation/normal"] == v["rank/normal"]
    assert (
        state["accounts"]["rotation/normal"]["cash"]
        == 10_000_000 + v["rotation/normal"]
    )
    assert state["accounts"]["rotation/normal"]["buys"] == 1


def test_missing_original_or_late_observation_never_backfills(tmp_path):
    rec = receipt(tmp_path)
    rank = rec["relay_ranking"]
    rank["stocks"][1].pop("ylimitupdays")
    assert cohorts(rank)["status"] == "gap"
    state = initial(run.at(PREV, "1517").isoformat())
    clock = Clock(DAY, "0947")
    run.morning(
        state,
        DAY,
        PREV,
        tmp_path,
        Quotes(clock),
        original,
        lambda: None,
        clock.now,
        clock.sleep,
    )
    assert state["days"][DAY]["entry"]["status"] == "gap"
    assert all(not a["lots"] for a in state["accounts"].values())
    assert (
        run.relay_plan(tmp_path, DAY, PREV, {"checkpoint": "other"})["status"] == "gap"
    )


def first_forty_opportunities():
    state = initial("2026-01-01T09:17:00+08:00")
    old = {
        "activated_at": state["activated_at"],
        "accounts": new_accounts(),
        "days": {},
    }
    report = clock_runner.report(old)
    for i in range(40):
        day = (dt.date(2026, 1, 2) + dt.timedelta(days=i)).isoformat()
        rotate = i % 2 == 0
        gates = {"rotation": rotate, "cash": False, "index": not rotate, "rank": True}
        effects = {}
        pnl = {}
        nav = {}
        fills = {}
        for n, a in state["accounts"].items():
            bought = gates[n.split("/")[0]] and i != 17
            effects[n] = [{"status": "model_buy", "basis": 100000}] if bought else []
            fills[n] = 100 if bought else 0
            pnl[n] = (500 + i if rotate else -600 - i) if bought else 0
            a["nav"] += pnl[n]
            a["cash"] = a["nav"]
            a["buys"] += int(bought)
            nav[n] = a["nav"]
        state["days"][day] = {
            "decision": {
                "status": "ready",
                "candidate": TARGET,
                "factors": {"gates": gates},
            },
            "entry": {"status": "observed", "fills": fills, "effects": effects},
            "close": {"gaps": {}, "nav": nav},
            "paired_pnl": pnl,
            "matured_on": day,
        }
    return day, old, report, state


def test_fixed_promotion_packet_is_guarded_immutable_and_weekly_bound(tmp_path):
    book = tmp_path / "output/research/entry_clock_forward"
    day, old, report, state = first_forty_opportunities()
    result = reports.publish_review(book, day, old, report, state, publish=True)
    item = result["studies"]["relay"]
    assert (
        item["stage"] == "app_pilot_review_due"
        and item["fixed_decision"]["blockers"] == []
    )
    assert all(
        r["status"] == "PASS" for r in item["fixed_decision"]["manifests"].values()
    )
    assert reports.publish_review(book, day, old, report, state, publish=True) == result
    run.store(
        book / "registration.json",
        {"protocol": state["protocol"], "activated_at": state["activated_at"]},
    )
    content = {
        p.relative_to(tmp_path).as_posix(): p.read_bytes()
        for p in (tmp_path / "output").rglob("*.json*")
    }
    assert (
        observe_entry_cycle(content, dt.date.fromisoformat(day))["status"] == "observed"
    )
    assert (
        observe_entry_cycle(content, dt.date(2025, 12, 31))["status"] == "not_observed"
    )
    from xiaocao.research.weekly_evidence import _capture

    end = dt.date.fromisoformat(day)
    manifest, captured = _capture(tmp_path, tmp_path / "fixed_snapshot", end)
    assert (
        observe_entry_cycle(captured, end)["studies"]["relay"]["weekly_action"]
        == "app_pilot_review_due"
    )
    later_day = end + dt.timedelta(days=1)
    assert later_day.weekday() < 5
    assert (
        observe_entry_cycle(captured, later_day)["studies"]["relay"]["weekly_action"]
        == "reconcile_missing_current_session"
    )
    captured[
        "output/research/entry_clock_forward/closed_sessions/"
        + later_day.isoformat()
        + ".json"
    ] = run.encode(
        dict(
            day=later_day.isoformat(),
            exchange="SSE",
            last_open=day,
            closed_rows=[dict(isOpen=0, calDate=later_day.strftime("%Y%m%d"))],
        )
    )
    assert observe_entry_cycle(captured, later_day)["through_review_date"]
    digest_path = next(path for path in captured if path.endswith("/trades.jsonl"))
    captured[digest_path] += b" "
    assert observe_entry_cycle(captured, end)["status"] == "invalid"
    content[
        "output/research/entry_clock_forward/evidence/"
        + result["source_hashes"]["cycle"]
        + ".json"
    ] = b"{}"
    assert (
        observe_entry_cycle(content, dt.date.fromisoformat(day))["status"] == "invalid"
    )

    assert item["comparisons"]["stress/rank"]["opportunity_days"] == 40
    assert item["comparisons"]["stress/rank"]["funded_days"] == 39
    frozen = (book / "milestones/relay-40.json").read_bytes()
    before = reports.publish_review(book, day, old, report, state)["studies"]["relay"]
    assert before["stage"] == "app_pilot_review_due"
    end = dt.date.fromisoformat(day)
    for i in range(1, 21):
        day = (end + dt.timedelta(days=i)).isoformat()
        # Reversing the cash-flow sign after the fixed sample must change the current review.

        bad = copy.deepcopy(state["days"]["2026-01-02"])
        bad["paired_pnl"].update({"rotation/normal": -3000, "rotation/stress": -3000})
        bad["matured_on"] = day
        state["days"][day] = bad
    later = reports.publish_review(book, day, old, report, state, publish=True)[
        "studies"
    ]["relay"]
    assert later["stage"] == "pause_pilot_review"
    assert later["recent_20"]["stress/cash"]["net_yuan"] == -600
    assert (
        later["subsequent_days"] == 20
        and later["fixed_decision"] == item["fixed_decision"]
    )
    assert frozen == (book / "milestones/relay-40.json").read_bytes()


def test_distinguish_flat_and_funded_missing_mark():
    state = initial("2026-10-01T16:00:00+08:00")
    gap = {"close": {"gaps": {"session": "scheduled_close_missing"}}}
    state["days"][DAY] = gap
    assert run.review(state)["gaps"] == [DAY] and run.review(state)["funded_gaps"] == []
    state["days"][PREV] = {"entry": {"fills": {"rank/stress": 100}}}
    assert run.review(state)["funded_gaps"] == [DAY]


def test_legacy_exit_links_only_to_unique_funded_prior_lot():
    name = "selected_0931/normal"

    def entry():
        return {
            "phases": {
                "0931": {
                    "effects": {
                        name: [
                            {
                                "status": "model_buy",
                                "code": TARGET,
                                "basis": 10000,
                                "shares": 100,
                            }
                        ]
                    }
                }
            }
        }

    def exit_day():
        return {
            "phases": {
                "1500": {
                    "effects": {
                        name: [
                            {
                                "status": "model_sell",
                                "code": TARGET,
                                "pnl": 300,
                                "shares": 100,
                            }
                        ]
                    }
                }
            }
        }

    days = {DAY: entry(), NEXT: exit_day()}
    lots, gaps = reports.clock_lots({"days": days})
    assert not gaps and lots[DAY, name, TARGET]["pnl"] == 300
    days[PREV] = entry()
    assert reports.clock_lots({"days": days})[1] == {name}


def test_weekly_owner_records_disposition_only_for_current_pass():
    from weekly_deep_review import _entry_cycle_responses

    plan = {
        "data_evidence_review": {
            "entry_cycle_review": {
                "status": "observed",
                "sha256": "abc",
                "studies": {"relay": {"weekly_action": "interim_review"}},
            }
        }
    }
    with pytest.raises(SystemExit, match="needs disposition"):
        _entry_cycle_responses(plan)
    item = {
        "source_sha256": "abc",
        "disposition": "refer_bounded_pilot",
        "reason": "checked",
        "owner": "weekly",
        "next_review": NEXT,
    }
    plan["entry_cycle_responses"] = {"relay": item}
    with pytest.raises(SystemExit, match="not current"):
        _entry_cycle_responses(plan)
    plan["data_evidence_review"]["entry_cycle_review"]["studies"]["relay"]["weekly_action"] = "collecting"
    with pytest.raises(SystemExit, match="not current"):
        _entry_cycle_responses(plan)
    item["disposition"] = "continue_shadow"
    assert _entry_cycle_responses(plan) == {"relay": item}

def test_matched_economics_keep_upside_and_losses_including_sign_changes():
    amounts = [(400, -300), (-200, 500), (0, 0), (300, 100)]
    dates = ["2026-01-0" + str(i) for i in range(1, 5)]
    rows = [dict(day=day, strat_cents=a, base_cents=b, funded=bool(a or b))
            for day, (a, b) in zip(dates, amounts)]
    diag = reports.diagnostics(rows, dates)
    assert diag["challenger_net_yuan"] == 5 and diag["control_net_yuan"] == 3
    assert diag["positive_profit_difference_yuan"] == 1 and diag["losses_avoided_yuan"] == 1
    assert diag["best_relative_day"] == dates[0]
    assert diag["best_day_difference_yuan"] == 7 and diag["ex_best_yuan"] == -5
    assert diag["best_share_of_positive_differences_pct"] == pytest.approx(700 / 9)
    assert diag["confirmed_tie_days"] == 1 and diag["funded_days"] == 3
    assert reports.diagnostics([], [])["net_yuan"] is None
    assert reports.diagnostics([rows[1]], dates[1:2])["best_share_of_positive_differences_pct"] is None
    with pytest.raises(ValueError, match="matched"):
        reports.diagnostics(rows[:-1], dates)


def test_first_new_20_settlements_get_research_review_without_reopening_failed_40(tmp_path):
    book = tmp_path / "entry_clock_forward"
    last, old, snapshot, cycle = first_forty_opportunities()
    # Concentrated net gains can justify a separate later study without earning
    # the fixed pilot eligibility. Leave one large gain and 39 small losses.
    for day, entry in cycle["days"].items():
        for cost in ("normal", "stress"):
            entry["paired_pnl"]["rotation/" + cost] = 100_000 if day == last else -100
    verdict_day = dt.date.fromisoformat(last) + dt.timedelta(days=3)
    first = reports.publish_review(book, verdict_day.isoformat(), old, snapshot, cycle, publish=True)
    outcome = first["studies"]["relay"]
    assert outcome["fixed_decision"]["decision"] == "retain_shadow_or_retire"
    assert "ex_best_yuan" in outcome["fixed_economic_shortfalls"]["stress/cash"]
    fixed_path = book / "milestones/relay-40.json"
    digest = fixed_path.read_bytes()
    template = copy.deepcopy(cycle["days"][last])
    dates = [(verdict_day + dt.timedelta(days=n)).isoformat() for n in range(1, 22)]
    # A late-maturing entry before the fixed decision cannot join this later cohort.
    cycle["days"][verdict_day.isoformat()] = dict(copy.deepcopy(template), matured_on=verdict_day.isoformat())
    for day in dates[:19]:
        cycle["days"][day] = dict(copy.deepcopy(template), matured_on=day)
    def study():
        return reports.publish_review(book, max(cycle["days"]), old, snapshot, cycle)["studies"]["relay"]
    assert "post_decision_review" not in study()
    cycle["days"][dates[19]] = dict(copy.deepcopy(template), matured_on=dates[19])
    result = study()
    assert result["stage"] == "retain_shadow_or_retire"
    followup = result["post_decision_review"]
    assert followup["authority"] == 0 and followup["stage"] == "human_research_review_due"
    assert followup["dates"] == dates[:20]
    cycle["days"][dates[20]] = dict(copy.deepcopy(template), matured_on=dates[20])
    assert study()["post_decision_review"] == followup
    cycle["days"][dates[20]]["close"]["gaps"] = {TARGET: "unverified bid"}
    later_gap = study()
    assert later_gap["current_blockers"]
    assert later_gap["post_decision_review"] == followup
    # A historical quote gap *after* the twentieth entry can still affect its final sale.
    cycle["days"][dates[19]]["matured_on"] = dates[20]
    affected = study()["post_decision_review"]
    assert affected["stage"] == "reconcile_sources" and affected["last_recorded_exit"] == dates[20]
    assert affected["source_gap_dates"] == [dates[20]]
    assert affected["comparisons"]["stress/cash"]["conditional_model"]["dates"] == [dates[19]]
    cycle["days"][dates[3]]["close"]["gaps"] = {"session": "missed"}
    assert study()["post_decision_review"]["stage"] == "reconcile_sources"
    assert fixed_path.read_bytes() == digest

@pytest.mark.parametrize("missed_session", [False, True])
def test_partial_exit_then_missing_bid_or_session_keeps_later_income_conditional(missed_session):
    # One complete cohort predates the gap, another sells in two tickets across it.
    # A later observed tie still depends on cash that might have differed since that gap.
    name, ctl = "selected_0946/stress", "selected_0931/stress"
    ds = ["2026-12-%02d" % i for i in range(1, 8)]
    def fill(kind, qty, day, gain=0):
        return {"status":kind, "code":TARGET, "shares":qty, "basis":100_000, "pnl":gain, "entry_day":day}
    days = {d: {"phases":{}} for d in ds}
    days[ds[0]]["phases"]["0946"] = {"effects":{name:[fill("model_buy",100,ds[0])]}}
    days[ds[1]]["phases"]["1500"] = {"effects":{name:[fill("model_sell",100,ds[0],150)]}}
    days[ds[2]]["phases"]["0946"] = {"effects":{name:[fill("model_buy",200,ds[2])]}}
    days[ds[3]]["phases"]["1500"] = {"effects":{name:[fill("model_sell",100,ds[2],20)]}}
    days[ds[4]]["phases"]["1500"] = ({"status":"gap"} if missed_session else
                                     {"status":"gap","effects":{name:[{"status":"sell_guard_missing"}]}})
    days[ds[5]]["phases"]["1500"] = {"effects":{name:[fill("model_sell",100,ds[2],30)]}}
    lots, unbound = reports.clock_lots({"days":days})
    assert not unbound
    first = clock_runner.first_unpriced_events(days, ds, "selected", name)
    assert first == [ds[4], "1500"]
    rows = reports.observations("selected", [ds[0],ds[2],ds[6]], lots, {})["stress/selected_0931"]
    old = {"first_unpriced_path_event":{name:first}}
    bounds = reports.settlement_evidence("selected", {"stress/selected_0931":rows}, lots, {}, old, {})
    row = reports.confirmed_economics(rows, *bounds["stress/selected_0931"])
    assert row["opportunity_days"] == 1 and row["net_yuan"] == 1.5
    assert row["confirmed_tie_days"] == 0 and row["ex_best_yuan"] is None
    assert row["conditional_model"]["dates"] == [ds[2],ds[6]]
    assert row["conditional_model"]["net_yuan"] == .5
