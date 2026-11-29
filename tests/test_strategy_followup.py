import datetime as dt
import hashlib
import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from xiaocao.research import strategy_followup as f

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_day_limit_pair as pair

DAY = "2026-11-30"
D2 = "2026-12-01"


def observations(day, vol):
    codes = [lot[0] for lot in f.LEGACY.values()]
    points = {c: {"trade": 20, "vol": vol} for c in codes}
    guards = {c: {"code": c, "upper": 23, "down": 17, "bid_price": 0, "bid_shares": 0, "quote_at": day+"T15:00:00+08:00"} for c in codes}
    return points, guards


def captured(tmp_path, path, content):
    raw = content if isinstance(content, bytes) else pair.encode(content)
    digest = hashlib.sha256(raw).hexdigest()
    snapshot = tmp_path / digest
    snapshot.write_bytes(raw)
    return dict(path=path, snapshot_path=str(snapshot), sha256=digest, status="captured")


def make_plan(files, day=DAY):
    review = dict(owner="weekly owner", next_review="2026-12-11", summary="本周核对冻结原单与可卖收盘")
    responses = {name: dict(review, costs={key: {"gap": "缺少11月30日原单逐笔退出"} for key in f.COSTS}) for name in f.ARMS}
    responses.update({name: dict(review) for name in f.LEGACY})
    responses["input_manifest_sha256"]="a"*64
    return dict(date=day, strategy_followup_responses=responses, data_evidence_review={
        "as_of": day, "input_manifest": {"sha256": "a"*64, "files": files}})


def test_cross_session_partial_sale_and_unknown_first_available_close():
    pts,guards = observations(DAY, 50000)
    first=f.historical_observation(None,DAY,pts,guards,[])
    assert first["lots"]["kelai"]["normal"]["remaining"]==200
    assert first["lots"]["jindan"]["normal"]["remaining"]==0
    assert first["lots"]["jindan"]["stress"]["sales"][0]["basis_cents"]+first["lots"]["jindan"]["stress"]["remaining_basis_cents"]==1282928
    pts,guards=observations(D2,500000)
    next_day=f.historical_observation(first,D2,pts,guards,[])
    assert not f.historical_targets(next_day,"2026-12-02")
    late=f.historical_observation(None,D2,pts,guards,[])
    assert late["lots"]["kelai"]["normal"]["first_gap"]["day"]==DAY
    assert not f.historical_targets(late,"2026-12-02")
    # The upstream calendar says intervening weekdays were closed.
    day="2026-12-04"
    pts,guards=observations(day,500000)
    assert f.historical_observation(first,day,pts,guards,[])["lots"]["kelai"]["normal"]["remaining"]==0
    missed=f.historical_observation(first,day,pts,guards,[D2])
    assert missed["lots"]["kelai"]["normal"]["first_gap"]["day"]==D2


def test_real_close_to_weekly_history_without_contaminating_funded_accounts(tmp_path,monkeypatch):
    market,guards=observations(DAY,1_000_000)
    monkeypatch.setattr(pair,"source_points",lambda c,code,day: {"1500": market[code]})
    monkeypatch.setattr(pair,"close_guard",lambda c,code,day: guards[code])
    reg=dict(registered_at="2026-11-28T16:00:00+08:00", protocol=pair.PROTOCOL)
    result=pair.close_session(tmp_path,tmp_path,DAY,[DAY],reg,{"status":"gap","reason":"no seal"},None)
    assert not result["observed_points"] and result["historical_20261127"]["quote_evidence"]["close"]==market
    assert all(a["realized"]==0 for a in result["accounts"].values())
    originals=[dict(path=lot[4],sha256=lot[5],status="captured") for lot in f.LEGACY.values()]
    files=[*originals,captured(tmp_path,f.PROTOCOL,b"protocol"),captured(tmp_path,f.DAY_PAIR+DAY+".close.json",result)]
    plan=make_plan(files)
    state=f.weekly_state(plan)
    for name,lot in f.LEGACY.items():
        for cost,leg in state["studies"][name]["costs"].items():
            assert leg["remaining"]==0 and leg["sales"][0]["shares"]==lot[1]
            assert leg["sales"][0]["net_cents"]==leg["sales"][0]["proceeds_cents"]-leg["sales"][0]["basis_cents"]
    changed=deepcopy(result)
    changed["historical_20261127"]["lots"]["kelai"]["normal"]["sales"][0]["net_cents"]+=1
    changed.pop("receipt_sha256")
    changed["receipt_sha256"]=pair.sha(pair.encode(changed))
    plan["data_evidence_review"]["input_manifest"]["files"][-1]=captured(tmp_path,f.DAY_PAIR+DAY+".close.json",changed)
    assert f.weekly_state(plan)["studies"]["kelai"]["coverage_gap"]


def test_pending_no_bid_forbids_lookahead_and_true_zero_is_distinct():
    pts,guards=observations(DAY,1_000_000)
    for code in guards:
        guards[code]["down"]=pts[code]["trade"]
        guards[code]["bid_shares"]=None
    obs=f.historical_observation(None,DAY,pts,guards,[])
    assert obs["lots"]["kelai"]["normal"]["first_gap"]["day"]==DAY
    for code in guards:guards[code]["bid_shares"]=0
    obs=f.historical_observation(None,DAY,pts,guards,[])
    assert obs["lots"]["kelai"]["normal"]["last_deferred"]==DAY
    assert f.historical_targets(obs,D2)==set(guards)


def test_week_requires_every_study_and_separate_cost_cases(tmp_path):
    assert f.weekly_state({"date":"2026-11-27"}) is None
    plan=make_plan([])
    assert f.weekly_state(plan)["studies"]["kelai"]["costs"]=={}
    row=plan["strategy_followup_responses"]["batch_paper"]
    row["costs"]["normal"]["net_cents"]=0
    with pytest.raises(ValueError,match="cannot supply"):
        f.weekly_state(plan)
    del row["costs"]["normal"]["net_cents"]
    del plan["strategy_followup_responses"]["whole_order"]
    with pytest.raises(ValueError,match="whole_order"):
        f.weekly_state(plan)


def test_owner_calculation_requires_dated_records_cash_arithmetic_and_separate_fee_bases(tmp_path):
    date=DAY
    code="603960.XSHG"
    spec=captured(tmp_path,f.PROTOCOL,b"registered")
    sources=[]
    for path in ("output/live/signal_snapshots.jsonl","output/live/paper_trades.jsonl"):
        sources.append(captured(tmp_path,path,pair.encode(dict(date=date,code=code,book="B",is_live=True,
            captured_at=date+"T09:26:00",ts=date+"T09:31:00",mode_exec_star=True,vb_star=True,side="BUY",shares=200,source="auto:mode_exec_star"))))
    plan=make_plan([spec,*sources])
    costs=plan["strategy_followup_responses"]["batch_paper"]["costs"]
    arms=f.ARMS["batch_paper"]
    lot=dict(entry_date=date,code=code,lot_id="lot1",capital_cents=300000,
             sources=[dict(path=r["path"],sha256=r["sha256"],locator="/0") for r in sources],
             arms={a:dict(bought=100,sold=100,purchase_cents=200000,proceeds_cents=202000,fees_cents=45) for a in arms})
    costs["normal"]={"pairs":[lot],"matured":1,"net_cents":dict.fromkeys(arms,1955),"fee_basis":dict.fromkeys(arms,"estimated")}
    state=f.weekly_state(plan)
    assert "owner_calculation" in state["studies"]["batch_paper"]["basis"]
    costs["normal"]["net_cents"]["original"]=0
    with pytest.raises(ValueError,match="totals"):
        f.weekly_state(plan)
    costs["normal"]["net_cents"]["original"]=1955
    lot["sources"][0]["locator"]="/7"
    with pytest.raises(ValueError,match="row unavailable"):
        f.weekly_state(plan)


def test_no_new_entries_keeps_existing_pnl_separate(tmp_path):
    row=dict(day=DAY,protocol="app-day-limit-pair-v1",split_trials={"2026-11-28":{"status":"closed"}})
    plan=make_plan([captured(tmp_path,f.PROTOCOL,b"registered"),captured(tmp_path,f.DAY_PAIR+DAY+".close.json",row)])
    plan["data_evidence_review"]["day_limit_pair"]={"status":"observed","current":True}
    case={"no_opportunity":"无新增100股试单分配","sessions":[DAY]}
    costs=plan["strategy_followup_responses"]["whole_order"]["costs"]
    costs["normal"]=case
    report="\n".join(f.render(f.weekly_state(plan)))
    assert "无新分配" in report and "既有持仓" in report
    case["sessions"]=[]
    with pytest.raises(ValueError,match="all trading sessions"):
        f.weekly_state(plan)

def test_single_signal_counts_prior_to_original_order_and_still_needs_uniform_control(tmp_path):
    path="output/live/signal_snapshots.jsonl"
    signal=dict(date=DAY,book="B",code="300829.XSHE",is_live=True,captured_at=DAY+"T09:29:00",
                mode_exec_star=True,vb_star=True)
    paper={"output/live/paper_trades.jsonl":[dict(book="B",side="BUY",date=DAY,ts=DAY+"T09:28:00")]}
    app={"output/live/book_b_live_execution/plan_intents/a.json":{"plan":dict(side="BUY",trade_date=DAY,
        created_at=DAY+"T01:26:00+00:00")}}
    for book,cache in (("batch_app",app),("batch_paper",paper)):
        with pytest.raises(ValueError,match="after first"):
            f._count_selected(book,DAY,[signal],[],cache)
    file=captured(tmp_path,path,pair.encode(signal))
    with pytest.raises(ValueError,match="uniform-half"):
        f._no_opportunities("batch_paper",{"no_opportunity":"test","sessions":[DAY]},
                            {path:file},{},dt.date.fromisoformat(DAY))

def test_historical_strict_exit_and_legacy_reconstruction_remain_distinct():
    pts, guards = observations(DAY, 1_000_000)
    for code, guard in guards.items():
        guard.update(down=20, upper=21, bid_price=0, bid_shares=300)
    new = f.historical_observation(None, DAY, pts, guards, [])
    assert new['closing_evidence_version'] == 2
    for leg in new['lots']['kelai'].values():
        assert leg['first_gap']['day'] == DAY and not leg['sales']
    # Older signed executions retain their original interpretation in the read-only verifier.
    legacy = f.historical_observation(None, DAY, pts, guards, [], evidence_version=1)
    assert 'closing_evidence_version' not in legacy
    assert legacy['lots']['kelai']['normal']['sales'][0]['shares'] == 300


def test_legacy_jindan_cost_remains_a_cash_charge_at_the_price_floor():
    quotes, guards = observations(DAY, 1_000_000)
    code = f.LEGACY["jindan"][0]
    guards[code].update(down=20, upper=24, bid_price=20, bid_shares=400)
    current = f.historical_observation(None, DAY, quotes, guards, [])
    previous = f.historical_observation(None, DAY, quotes, guards, [], evidence_version=1)
    for cost in ("normal", "stress"):
        sale = current["lots"]["jindan"][cost]["sales"][0]
        legacy = previous["lots"]["jindan"][cost]["sales"][0]
        assert sale["price"] == 20 and sale["shares"] == 400 and sale["fee_cents"] == 80
        assert sale["impact_cents"] == (1600 if cost == "stress" else 0)
        assert sale["proceeds_cents"] == legacy["proceeds_cents"]
        assert sale["proceeds_cents"] + sale["impact_cents"] + sale["fee_cents"] == 800_000
