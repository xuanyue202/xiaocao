"""Immutable Friday discovery, prospective eligibility and handoff. Research only."""
import datetime as dt
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from xiaocao.research import weekly_insights as insights


def encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


SOURCE = "output/research/shortline_experiments/example/observation.json"


def plan_for(tmp_path, day, content, previous=()):
    content = {**content, SOURCE: encoded({"as_of": day, "check": "current"}), insights.WEEKLY_LEDGER:
               b"".join(encoded({"date": state["as_of"], "strategy_insights": state}) + b"\n" for state in previous)}
    files = []
    for path, raw in content.items():
        dest = tmp_path / sha(raw)
        dest.write_bytes(raw)
        files.append({"path": path, "sha256": sha(raw), "status": "captured", "snapshot_path": str(dest)})
    inventory = insights.inventory(content, day)
    manifest = {"files": files}
    manifest["sha256"] = sha(encoded(manifest))
    evidence = [{"path": SOURCE, "sha256": sha(content[SOURCE]), "locator": "$"}]
    one = dict(reason="原单对比样本少，还需独立信号", rival="单一赢家驱动", falsifier="剔除赢家后翻负",
               milestone="获得下一组已结持仓净收益", owner="weekly research", next_review="2027-04-01",
               disposition="continue_paper", evidence=evidence,registration_blocker="先核首份原始资金对照")
    return {"date": day, "data_evidence_review": {"as_of": day, "input_manifest": manifest,
            "strategy_insight_inventory": inventory}, "strategy_insight_responses":
            {"input_manifest_sha256": manifest["sha256"], "discovery": dict(reason="查过原单与模式分化", new_ids=[], evidence=evidence),
             "items": {key: {**one,"thesis": row["thesis"]} for key,row in inventory["open"].items()}}}


def test_new_discovery_is_required_across_weeks_and_cannot_reopen_as_new(tmp_path):
    p = plan_for(tmp_path, "2026-12-04", {})
    assert insights.weekly_state({"date": "2026-11-27"}) is None
    a = p["strategy_insight_responses"]
    a["discovery"]["new_ids"] = ["night-gap"]
    a["items"]["night-gap"] = {**a["items"][insights.SEED], "thesis": "真实卖点的隔夜缺口可解释损失"}
    state = insights.weekly_state(p)
    q = plan_for(tmp_path, "2026-12-11", {}, [state])
    b = q["strategy_insight_responses"]["items"]
    orig = b.pop("night-gap")
    with pytest.raises(ValueError, match="unreviewed"):
        insights.weekly_state(q)
    b["night-gap"] = dict(orig, thesis="new hypothesis")
    with pytest.raises(ValueError, match="registered thesis"):
        insights.weekly_state(q)
    b["night-gap"] = dict(orig, disposition="retire")
    closed = insights.weekly_state(q)
    assert closed["items"]["night-gap"]["first_seen"] == state["as_of"] and insights.render(closed)
    final = plan_for(tmp_path, "2026-12-18", {}, [state, closed])
    final["strategy_insight_responses"]["discovery"]["new_ids"] = ["night-gap"]
    with pytest.raises(ValueError, match="reuse"):
        insights.weekly_state(final)


def test_citation_and_frozen_prior_are_rechecked(tmp_path):
    p = plan_for(tmp_path, "2026-12-04", {})
    p["data_evidence_review"]["strategy_insight_inventory"]["open"].clear()
    with pytest.raises(ValueError, match="prior decisions"):
        insights.weekly_state(p)
    p = plan_for(tmp_path, "2026-12-04", {})
    x = p["strategy_insight_responses"]["discovery"]["evidence"][0]
    x["sha256"] = "f"*64
    with pytest.raises(ValueError, match="citation hash"):
        insights.weekly_state(p)
    x["sha256"] = p["data_evidence_review"]["input_manifest"]["files"][0]["sha256"]
    x["locator"] = "line:500"
    with pytest.raises(ValueError, match="only valid for a JSONL"):
        insights.weekly_state(p)


def seed_data():
    root = Path(__file__).resolve().parents[1]
    return {k:(root/k).read_bytes() for k in (insights.REGISTRY, insights.SEED_PROTOCOL)}


HANDOFF = {"app_owner": "APP simulation owner", "budget_yuan": 3000, "max_assignments": 5, "end_date": "2027-03-01",
           "stop": "hold on unreconciled assignment", "rollback": "disable new slots, retain exits",
           "paired_shadow":"same original paper order", "authority_basis": "submit to the APP owner for §10 review"}


def test_registered_guard_rows_and_fixed_decision_cannot_be_reopened(tmp_path):
    from xiaocao.research.mode_cash_guard_runs import registration_digest, source_digest

    raw = seed_data()
    declaration = json.loads(raw[insights.SEED_PROTOCOL])
    day = declaration["decision_date"]
    dates = ["2026-12-07","2026-12-08","2026-12-09","2026-12-10","2026-12-11","2027-01-04",
             "2027-01-05","2027-01-06","2027-01-07","2027-01-08"]
    report = {"as_of":day,"status":"observed","lots":{},"costs":{},"source_sha256":{},
              "post_registration":{"registered_day":"2026-11-30","costs":{}}}
    for date in dates:
        report["lots"][date+"/test"] = {"date":date,"exit_date":(dt.date.fromisoformat(date)+dt.timedelta(days=1)).isoformat(),
            "decision":"cash","mode":"low","mode_state_window":10,"mode_evidence_latest_date":date,
            "original_ticket_cost_cents":{"normal":100000,"stress":100000}}
    rows, files = {}, {}
    folder = "output/research/runs/mode-cash-forward-" + day + "/"
    for cost,edge in (("normal",3000),("stress",2000)):
        base = {"nav_cents":{"2026-11-30":10000,"2026-12-31":10020,day:10040},"max_drawdown_pct":3,"open_shares":{},
                "lot_contribution_cents":dict.fromkeys(report["lots"],0)}
        variant = {"nav_cents":{"2026-11-30":10000,"2026-12-31":10500,day:11000},"max_drawdown_pct":2,"open_shares":{},
                   "delta_pp":9.6,"delta_ex_best_pp":2,"lot_contribution_cents":{k:edge+200*(i%3) for i,k in enumerate(report["lots"])}}
        report["costs"][cost]={"original":base}
        report["post_registration"]["costs"][cost]={"mode_cash":variant}
        pairs = insights.guard_rows(report,"2026-11-30",cost)
        rows[cost] = pairs
        tr = b"".join(encoded(t)+b"\n" for t in pairs)
        prefix = cost + "/"
        manifest = {"schema_version":1,"created_at":day,"run_id":"mode-"+cost,"protocol_id":declaration["protocol_id"],
                    "hypothesis_id":declaration["hypothesis_id"],"inputs":{"n_rows":len(pairs),"trades_sha256":sha(tr)},
                    "artifacts":{"trades":folder+prefix+"trades.jsonl","verdict":folder+prefix+"verdict.json"},
                    "parameters":{**{k:declaration[k] for k in ("n_tried","alpha","min_days")},"cache_only":True},
                    "verdict":{"status":"PASS"},"diagnostics":{"coverage":{"n":10}},"git":{"commit":"abcd","dirty":False}}
        files.update({prefix+"manifest.json":encoded(manifest),prefix+"trades.jsonl":tr,prefix+"verdict.json":encoded({"verdict":"PASS"})})
    pair = {"schema_version":1,"registered_day":"2026-11-30","decision_date":day,"registration_sha256":registration_digest(declaration),
            "source_sha256":source_digest(declaration,report,rows),"files":{k:sha(v) for k,v in files.items()}}
    def make(when, prior=()):
        p = plan_for(tmp_path,when,{**raw,**{folder+k:v for k,v in files.items()},folder+"pair.json":encoded(pair)},prior)
        p["data_evidence_review"]["mode_cash_review"]={**report,"as_of":when}
        return p

    ready = make(day)
    with pytest.raises(ValueError,match="qualified study"):
        insights.weekly_state(ready)
    line = ready["strategy_insight_responses"]["items"][insights.SEED]
    line.update(disposition="refer_app_review",handoff=dict(HANDOFF,end_date="2027-03-01"))
    approved = insights.weekly_state(ready)
    assert approved["items"][insights.SEED]["fixed_decision"]["qualification"]
    later = make("2027-02-05",[approved])
    later["strategy_insight_responses"]["items"][insights.SEED].update(disposition="hold_app_pilot",next_review="2027-02-12")
    assert insights.weekly_state(later)["items"][insights.SEED]["referred_at"]==day
    # Even with every transport digest overwritten, unrelated numeric guard pairs disagree with the funded original.
    bad = json.loads(files["stress/trades.jsonl"].splitlines()[0])
    bad["strat_ret"] += .05
    files["stress/trades.jsonl"]=encoded(bad)+b"\n"+files["stress/trades.jsonl"].split(b"\n",1)[1]
    doc=json.loads(files["stress/manifest.json"]);doc["inputs"]["trades_sha256"]=sha(files["stress/trades.jsonl"])
    files["stress/manifest.json"]=encoded(doc)
    pair["files"]={k:sha(v) for k,v in files.items()}
    p=make(day)
    p["strategy_insight_responses"]["items"][insights.SEED]["disposition"]="refer_app_review"
    with pytest.raises(ValueError,match="qualified frozen"):
        insights.weekly_state(p)
    p["strategy_insight_responses"]["items"][insights.SEED]["disposition"]="continue_paper"
    insufficient=insights.weekly_state(p)
    assert "economics disagree" in insufficient["items"][insights.SEED]["decision_blocker"]
    later=make("2027-02-05",[insufficient])
    later["strategy_insight_responses"]["items"][insights.SEED].update(disposition="refer_app_review",next_review="2027-02-12")
    with pytest.raises(ValueError,match="qualified frozen"):
        insights.weekly_state(later)


def native_sources(day):
    prefix = "output/research/entry_clock_forward/"
    reg = {"protocol":{"id":"relay-cycle-forward-v1"}, "activated_at":"2026-11-28T12:00:00+08:00"}
    clock, cycle = encoded({"days":{day:{}}}), encoded({"days":{day:{}}, **reg})
    run_dir = "output/research/runs/registered-clock/"
    trades = encoded({"day":day}) + b"\n"
    run = encoded({"inputs":{"trades_sha256":sha(trades)},"verdict":{"status":"PASS"}})
    src = {"clock":sha(clock), "cycle":sha(cycle)}
    fixed = {"study":"selected","decision":"app_pilot_review_due","as_of":day,"source_hashes":src,
             "dates":[day],"blockers":[],"manifests":{"stress/control":{"path":run_dir+"manifest.json",
             "sha256":sha(run),"status":"PASS"}}}
    report = {"as_of":day,"dates":[day],"source_hashes":src,"protocol_sha256":sha(encoded(reg["protocol"])),
              "cycle_dispositions":{},"cycle_gaps":[],"studies":{"selected":{"stage":"app_pilot_review_due",
               "fixed_decision":fixed,"current_blockers":[]},"cold":{"stage":"collecting"},"relay":{"stage":"collecting"}}}
    return {prefix+"registration.json":encoded(reg),prefix+"evidence/"+sha(clock)+".json":clock,
            prefix+"evidence/"+sha(cycle)+".json":cycle,prefix+"milestones/selected-40.json":encoded(fixed),
            prefix+"reviews/"+day+".json":encoded(report),run_dir+"manifest.json":run,run_dir+"trades.jsonl":trades,
            run_dir+"verdict.json":encoded({"verdict":"PASS"})}


def test_native_due_uses_frozen_registration_and_handoff_on_first_qualifying_friday(tmp_path):
    from tests.test_weekly_pilot_milestone import genuine_native_sources

    d = "2027-02-05"
    p = plan_for(tmp_path, d, genuine_native_sources(d))
    inv = p["data_evidence_review"]["strategy_insight_inventory"]
    assert set(inv["native_due"]) == {"entry-cycle-selected"}
    native = inv["native_due"]["entry-cycle-selected"]
    p["entry_cycle_responses"] = {"selected":{"disposition":"refer_bounded_pilot","source_sha256":native["source_sha256"]}}
    item = p["strategy_insight_responses"]["items"]["entry-cycle-selected"]
    item.update(disposition="refer_app_review", handoff=HANDOFF)
    assert insights.weekly_state(p)["items"]["entry-cycle-selected"]["eligible_review"] == native
    bad = deepcopy(p)
    bad["data_evidence_review"]["strategy_insight_inventory"]["native_due"].clear()
    with pytest.raises(ValueError, match="frozen ledger"):
        insights.weekly_state(bad)
    no_source = plan_for(tmp_path, "2027-02-12", genuine_native_sources(d))
    assert no_source["data_evidence_review"]["strategy_insight_inventory"]["native_due"] == {}


def test_sparse_declared_native_pass_keeps_a_reconciliation_obligation(tmp_path):
    d="2026-12-04"
    p=plan_for(tmp_path,d,native_sources(d))
    inv=p["data_evidence_review"]["strategy_insight_inventory"]
    key="entry-cycle-selected"
    assert not inv["native_due"] and key in inv["native_gaps"] and key in inv["open"]
    item=p["strategy_insight_responses"]["items"][key]
    item["disposition"]="repair_evidence"
    assert insights.weekly_state(p)["items"][key]["decision_blocker"]
    item["disposition"]="refer_app_review"
    with pytest.raises(ValueError,match="native evidence gap"):
        insights.weekly_state(p)


def test_pilot_handoff_cannot_reset_or_claim_an_earlier_assignment(tmp_path):
    from tests.test_weekly_pilot_milestone import genuine_native_sources

    captures = genuine_native_sources("2027-02-12", fixed_day="2027-02-05")
    first = plan_for(tmp_path, "2027-02-05", captures)
    key = "entry-cycle-selected"
    def set_action(p, action, response):
        n = p["data_evidence_review"]["strategy_insight_inventory"]["native_due"][key]
        p["entry_cycle_responses"] = {"selected":{"disposition":response,"source_sha256":n["source_sha256"]}}
        item = p["strategy_insight_responses"]["items"][key]
        item["disposition"] = action
        return item
    set_action(first, "refer_app_review", "refer_bounded_pilot")["handoff"]=HANDOFF
    old = insights.weekly_state(first)
    new = plan_for(tmp_path, "2027-02-12", captures, [old])
    line = set_action(new, "refer_app_review", "refer_bounded_pilot")
    assert insights.weekly_state(new)["items"][key]["referred_at"]=="2027-02-05"
    line["handoff"] = dict(HANDOFF,budget_yuan=5000)
    with pytest.raises(ValueError, match="renewed or enlarged"):
        insights.weekly_state(new)
    line.pop("handoff")
    set_action(new, "hold_app_pilot", "hold_pilot")
    assert insights.weekly_state(new)["items"][key]["handoff"] == HANDOFF

    folder = "output/live/book_b_live_execution/strategy_pilots/"+key+"/"
    auth = folder + "authorization.json"
    event = folder + "assignments/2027-02-03.json"
    scope = dict(environment="app_server_simulation",experiment=key,maximum_yuan=3000,maximum_assignments=5)
    auth_bytes = encoded({"scope":scope, "enabled_at":"2027-02-02T09:00:00+08:00"})
    event_bytes = encoded({"scope":scope, "day":"2027-02-03"})
    p = plan_for(tmp_path, "2027-02-12", {**captures,auth:auth_bytes,event:event_bytes}, [old])
    set_action(p, "monitor_app_pilot", "refer_bounded_pilot")["pilot_refs"] = [
        {"path":n,"sha256":sha(raw),"locator":"$"} for n,raw in ((auth,auth_bytes),(event,event_bytes))]
    with pytest.raises(ValueError, match="pilot registration"):
        insights.weekly_state(p)

    for extra in ({folder+"pause":b"risk stop"},
                  {folder+"assignments/2027-02-0"+str(i)+".json":encoded({"day":"2027-02-0"+str(i)}) for i in range(5,10)}):
        p = plan_for(tmp_path,"2027-02-12",{**captures,auth:auth_bytes,**extra},[old])
        set_action(p,"refer_app_review","refer_bounded_pilot")
        with pytest.raises(ValueError,match="hold or retire"):
            insights.weekly_state(p)
        set_action(p,"hold_app_pilot","hold_pilot")
        assert insights.weekly_state(p)["items"][key]["disposition"] == "hold_app_pilot"


def test_scalar_citation_in_old_week_and_future_ancestor_fail(tmp_path):
    old = "output/research/shortline_experiments/example/old.json"
    raw = encoded({"as_of":"2026-12-11","rows":[{"date":"2026-11-01","price":1},{"date":"2026-12-15","price":2}]})
    p = plan_for(tmp_path, "2026-12-11", {old:raw})
    r = {"path":old,"sha256":sha(raw),"locator":"/rows/0/price"}
    p["strategy_insight_responses"]["discovery"]["evidence"]=[r]
    with pytest.raises(ValueError, match="current-week"):
        insights.weekly_state(p)
    r["locator"] = "/rows/1/price"
    with pytest.raises(ValueError, match="future evidence"):
        insights.weekly_state(p)
    p["data_evidence_review"]["mode_cash_review"] = {"as_of":"2026-12-11", "status":"evidence_gap","reasons":["missing"]}
    p["strategy_insight_responses"]["discovery"]["evidence"] = [{"path":"@weekly/mode_cash_review",
                                          "sha256":p["data_evidence_review"]["input_manifest"]["sha256"],"locator":"/reasons"}]
    assert insights.weekly_state(p)["discovery"]["new_ids"] == []
