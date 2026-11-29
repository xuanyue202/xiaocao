"""A missing preferred Paper seat and concentrated allocation survive the frozen weekly review."""
import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest
from xiaocao.kol.publication import canonical_sha256
from xiaocao.live.kol_policy import decision_sha256
from xiaocao.live.paper_decision_support import consumption_path
from xiaocao.live.trading_runner import frozen_rows_digest
from xiaocao.research import paper_reserve_coverage as reserve
from xiaocao.research import weekly_evidence

DAY = "2026-11-30"
AS_OF = dt.date.fromisoformat(DAY)


def signed(row, field="receipt_sha256", digest=decision_sha256):
    return {**row, field: digest(row)}


def dump(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, ensure_ascii=False))


def files(root, *, buy=True, scale=1, first_star=True, nav=20000, extra_mode=False, mode_evidence=None):
    snapshot = root / reserve.LIVE / "morning_bundles" / DAY / ("b" * 64) / "original/snapshot.jsonl"
    snapshot.parent.mkdir(parents=True)
    rows = [dict(code=f"{i:06d}.XSHE", date=DAY, book="B", is_live=True, name=str(i),
                 mode="A" if i < 9 else "B", mode_exec_star=i == 9 or (i == 1 and first_star), mode_trade_eligible=True,
                 mode_exec_target_weight=.25 if i == 9 or (i == 1 and first_star) else 0, mode_exec_candidate_rank=i)
            for i in range(1,10)]
    codes = [r["code"] for r in rows]
    rows[0].update(mode_evidence or {})
    if extra_mode:
        rows.append({**rows[0], "mode": "C", "mode_exec_star": False, "mode_exec_target_weight": 0})
    snapshot.write_text("".join(json.dumps(r) + "\n" for r in rows))
    binding = dict(market_date=DAY, strategy_run_id="frozen", strategy_sha="f", snapshot_sha256=frozen_rows_digest(rows),
                   snapshot_raw_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest(), snapshot_row_count=len(rows),
                   checkpoint_sha256="c"*64)
    dump(root / reserve.LIVE / "morning_consumers" / f"paper-{DAY}.json",
         dict(**binding, snapshot_path=str(snapshot), published_at=DAY+"T09:26:01+08:00", status="ready"))
    adj = signed(dict(schema_version="book-b-adjudication.v1", runtime="paper", book="B", input_coverage="complete_frozen_batch", freeze=binding,
                      allocation_adapter="ranked_eligible_reserve_pool_then_board_lots",
                      baseline_codes=[r["code"] for r in rows if r["mode_exec_star"]], strategy_codes=[codes[0],codes[-1]]))
    identity = dict(book="B", runtime="paper", pick=reserve.PICK, date=DAY)
    risk = signed(dict(account_id="paper:B", book="B", runtime="paper",
                       valuation=dict(initial_capital=nav, realized_pnl=0, account_id="paper:B",
                                      account_equation_reconciled=True)))
    qty = int(10 * scale) * 100 if buy else 0
    fill = dict(entry_cash_out=qty * 10.001, entry_fee=qty * .001)
    slot = dict(code=codes[0], baseline_target_weight=.5, baseline_shares=1000, final_shares=qty,
                risk_receipt_sha256=risk["receipt_sha256"], effective_scale=scale, gross_notional=qty*10, **fill)
    claim = signed(dict(**identity, schema_version="paper-policy-consumption.v1", status="claimed" if buy else "no_buy", baseline_codes=codes[:1], slots=[slot],
                        snapshot_sha256=binding["snapshot_raw_sha256"], strategy_adjudication=adj, risk_receipt=risk))
    cp = consumption_path(root, DAY, reserve.PICK)
    dump(cp,claim)
    dump(cp.with_suffix(".result.json"),signed(dict(**identity, schema_version="paper-policy-result.v1", status="bought" if buy else "no_buy",
             consumption_sha256=claim["receipt_sha256"], buy_count=int(buy),
             entries=[{"code":codes[0],"shares":qty,"price":10,**fill}] if buy else [])))
    run = root / reserve.LIVE / "auto/runs/20261130T010910-abc"
    dump(run / "manifest.json",dict(automation="morning-execute",automation_id=reserve.OWNER,thread_id="test-thread",
                                    market_date=DAY,run_id=run.name))
    capture_binding = dict(checkpoint_sha256=binding["checkpoint_sha256"],snapshot_raw_sha256=binding["snapshot_raw_sha256"],
                           automation_id=reserve.OWNER,thread_id="test-thread",run_dir=str(run))
    dump(run / f"paper-opening-high-{DAY}.json",signed(dict(date=DAY,schema_version="paper-opening-high-capture.v1",
         adjudication_sha256=adj["receipt_sha256"],observation_status="eligible_cost_capture", binding=capture_binding,
         proofs={k:{"observations":[], "binding":capture_binding, "request":{"codes":",".join(codes[:8])}}
                 for k in codes[:8]}),"sha256",canonical_sha256))


def test_original_priority_outside_actual_capture_reaches_weekly_and_keeps_zero_authority(tmp_path):
    files(tmp_path)
    report = weekly_evidence.build_weekly_evidence(tmp_path, as_of=AS_OF, snapshot_dir=tmp_path / "frozen")
    view = report["paper_reserve_coverage"]
    assert view["authority"] == 0
    day, = view["sessions"]
    assert day["priority_outside_capture"] == ["000009.XSHE"]
    assert day["weight_increases"] == ["000001.XSHE"]
    q, omitted = day["seats"]
    assert (q["frozen_target_weight"],q["allocated_target_weight_before_risk"],q["paper_bought_shares"]) == (.25,.5,1000)
    assert omitted["allocated_target_weight_before_risk"] is None and omitted["paper_bought_shares"] == 0
    assert "000009.XSHE" in "\n".join(reserve.render(view))
    assert report["research_runs"] == []
    assert not weekly_evidence.verify_snapshots(report)
    assert not reserve.weekly({}, dt.date(2026,11,27))["sessions"]


def test_verified_zero_missing_terminal_and_wrong_run_are_distinct(tmp_path):
    files(tmp_path,buy=False)
    contents = {str(p.relative_to(tmp_path)):p.read_bytes() for p in reserve.source_paths(tmp_path,AS_OF)}
    zero = reserve.observe_day(contents,DAY)
    assert zero["status"] == "observed" and zero["terminal"] == "no_buy"
    assert zero["seats"][0]["allocated_shares_before_risk"] == 1000 and zero["seats"][0]["approved_shares"] == 0
    result = str(consumption_path(Path(),DAY,reserve.PICK).with_suffix(".result.json"))
    missing = reserve.observe_day({k:v for k,v in contents.items() if k != result},DAY)
    assert missing["status"] == "gap" and "seats" not in missing
    damaged = dict(contents)
    damaged[result] = json.dumps({**json.loads(contents[result]),"status":"bought"}).encode()
    assert reserve.observe_day(damaged,DAY)["status"] == "gap"
    run = next(k for k in contents if k.endswith("manifest.json"))
    damaged = dict(contents)
    damaged[run] = json.dumps({**json.loads(contents[run]),"thread_id":"other"}).encode()
    assert reserve.observe_day(damaged,DAY)["status"] == "gap"


@pytest.mark.parametrize(("value", "latest", "window", "extra", "decision", "reason"), [
    (.25, "2026-11-27", 5, False, "keep", None),
    (0, "2026-11-27", 5, False, "cash", None),
    (-.25, "2026-11-27", 20, False, "cash", None),
    (None, "2026-11-27", 5, False, "unknown", "missing_mode_return"),
    (False, "2026-11-27", 5, False, "unknown", "missing_mode_return"),
    (-1, None, 5, False, "unknown", "unproven_prior_evidence_date"),
    (-1, DAY, 5, False, "unknown", "unproven_prior_evidence_date"),
    (-1, "2026-12-01", 5, False, "unknown", "unproven_prior_evidence_date"),
    (-1, "2026-11-27", None, False, "unknown", "missing_mode_window"),
    (-1, "2026-11-27", 5, True, "unknown", "ambiguous_or_missing_mode"),
])
def test_cash_study_requires_a_unique_bought_mode_and_prior_dated_return(
        tmp_path, value, latest, window, extra, decision, reason):
    files(tmp_path, mode_evidence=dict(mode_return_raw=value, mode_evidence_latest_date=latest,
                                      mode_state_window=window), extra_mode=extra)
    contents = {str(p.relative_to(tmp_path)): p.read_bytes() for p in reserve.source_paths(tmp_path,AS_OF)}
    week = reserve.weekly(contents, AS_OF)
    lot, = week["mode_return_lots"]
    assert (lot["entry_date"], lot["code"], lot["paper_bought_shares"]) == (DAY, "000001.XSHE", 1000)
    assert (lot["decision"], lot["reason"]) == (decision, reason)
    assert week["mode_return_screen_gaps"] == []
    if decision in {"keep", "cash"}:
        assert (lot["mode_return_raw"], lot["mode_state_window"], lot["mode_evidence_latest_date"]) == (
            value, window, latest)
    if decision != "keep":
        assert f"{DAY} 000001.XSHE（1000 股）" in "\n".join(reserve.render(week))


def test_signed_buys_survive_independent_capture_gap_and_unbound_inputs_stay_unknown(tmp_path):
    files(tmp_path, mode_evidence=dict(mode_return_raw=0, mode_evidence_latest_date="2026-11-27", mode_state_window=5))
    contents = {str(p.relative_to(tmp_path)): p.read_bytes() for p in reserve.source_paths(tmp_path,AS_OF)}
    contents.pop(next(k for k in contents if "paper-opening-high" in k))
    day = reserve.observe_day(contents, DAY)
    assert day["status"] == "gap"
    assert day["mode_return_lots"][0]["decision"] == "cash"
    key = next(k for k in contents if k.endswith("snapshot.jsonl"))
    contents[key] += b"\n"
    week = reserve.weekly(contents, AS_OF)
    assert week["sessions"][0]["status"] == "gap"
    assert week["mode_return_lots"][0]["reason"] == "unverified_snapshot"
    contents.pop(str(consumption_path(Path(), DAY, reserve.PICK).with_suffix(".result.json")))
    week = reserve.weekly(contents, AS_OF)
    assert week["mode_return_lots"] == [] and week["mode_return_screen_gaps"][0]["day"] == DAY


@pytest.mark.parametrize(("qty", "reason"), [(1100, "unverified_approved_shares"),
                                             (0, "invalid_terminal_shares"), (10.5, "invalid_terminal_shares")])
def test_quantity_inconsistent_with_signed_approval_cannot_trigger_cash(tmp_path, qty, reason):
    files(tmp_path, mode_evidence=dict(mode_return_raw=-1, mode_evidence_latest_date="2026-11-27", mode_state_window=5))
    contents = {str(p.relative_to(tmp_path)): p.read_bytes() for p in reserve.source_paths(tmp_path, AS_OF)}
    path = str(consumption_path(Path(), DAY, reserve.PICK).with_suffix(".result.json"))
    result = json.loads(contents[path])
    result["entries"][0]["shares"] = qty
    del result["receipt_sha256"]
    contents[path] = json.dumps(signed(result)).encode()
    day = reserve.observe_day(contents, DAY)
    assert day["status"] == "gap"
    lot, = day["mode_return_lots"]
    assert (lot["decision"], lot["reason"]) == ("unknown", reason)


def posted(root, status="closed", scale=1):
    qty = int(10 * scale) * 100
    identity = dict(code="000001.XSHE", book="B", shares=qty)
    position = dict(**identity, source="auto:mode_exec_star", entry_date=DAY, entry_price=10,
                    gross_notional=qty*10, entry_cash_out=qty*10.001, entry_fee=qty*.001, status=status,
                    mode_exec_target_weight=.5*scale)
    trades = [dict(**identity, source=position["source"], date=DAY, price=10, gross_notional=qty*10, fee=qty*.001, side="BUY")]
    if status == "closed":
        factor = qty / 1000
        position.update(exit_date="2026-12-07", exit_price=8, exit_cash_in=7999.2*factor, exit_fee=.8*factor, realized_pnl=-2001.8*factor)
        trades.append(dict(**identity, side="SELL", date=position["exit_date"], price=8, fee=.8*factor,
                           gross_notional=qty*8, realized_pnl=-2001.8*factor))
    for name, data in (("positions", [position]), ("paper_trades", trades)):
        (root / reserve.LIVE / f"{name}.jsonl").write_text("".join(json.dumps(r)+"\n" for r in data))


def test_individual_original_lot_carries_cash_until_verified_exit_in_later_week(tmp_path):
    files(tmp_path)
    posted(tmp_path)
    def build(day):
        report = weekly_evidence.build_weekly_evidence(tmp_path, as_of=dt.date.fromisoformat(day),
                                                       snapshot_dir=tmp_path / day)
        assert not weekly_evidence.verify_snapshots(report)
        return report["paper_reserve_coverage"]

    earlier, = build("2026-12-04")["attribution_events"]
    assert earlier["status"] == "open" and earlier["exit_date"] is None
    assert "capped_minus_original_cents" not in earlier["costs"]["normal"]
    week = build("2026-12-07")
    event, = week["attribution_events"]
    assert [s["day"] for s in week["sessions"]] == ["2026-12-07"]
    assert "2026-12-01" in {g["day"] for g in week["event_screen_gaps"]}
    assert (event["status"], event["exit_date"], event["posted"]["net_pnl_cents"]) == ("closed", "2026-12-07", -200180)
    assert set(week["ledger_sources"]) == {str(reserve.LIVE / f) for f in ("positions.jsonl", "paper_trades.jsonl")}
    assert event["costs"]["normal"] == dict(original_shares=1000, capped_shares=400, capped_shares_before_risk=400,
        original_debit_cents=1001010, capped_debit_cents=400704, cash_retained_cents=600306,
        original_net_pnl_cents=-202318, capped_net_pnl_cents=-81527, capped_minus_original_cents=120791)
    assert event["costs"]["stress"]["capped_minus_original_cents"] == 121871
    assert "+1,207.91" in "\n".join(reserve.render(week))


@pytest.mark.parametrize("first_star,scale,nav,capped", [(True,.5,20000,200), (True,.51,23960,200), (False,.5,20000,0)])
def test_original_risk_scale_applies_after_lot_rounding_and_zero_seat_can_remain_cash(tmp_path, first_star, scale, nav, capped):
    files(tmp_path, scale=scale, first_star=first_star, nav=nav)
    posted(tmp_path, scale=scale)
    later = dt.date(2026,12,7)
    paths = [*reserve.source_paths(tmp_path,later), *(tmp_path / reserve.LIVE).glob("*.jsonl")]
    contents = {str(p.relative_to(tmp_path)):p.read_bytes() for p in paths}
    event, = reserve.weekly(contents,later)["attribution_events"]
    assert event["status"] == "closed" and event["approved_target_weight"] == .5 * scale
    for cost in event["costs"].values():
        assert cost["original_shares"] == 500 and cost["capped_shares"] == capped
        assert cost["capped_minus_original_cents"] > 0
        if not capped:
            assert cost["capped_debit_cents"] == cost["capped_net_pnl_cents"] == 0


@pytest.mark.parametrize("fault", ["missing_sell", "duplicate_lot", "wrong_fee", "false_open"])
def test_lot_gap_never_matures_into_zero_or_cash_saving(tmp_path, fault):
    files(tmp_path)
    posted(tmp_path)
    pp = tmp_path / reserve.LIVE / "positions.jsonl"
    tp = tmp_path / reserve.LIVE / "paper_trades.jsonl"
    trades, lot = [json.loads(s) for s in tp.read_bytes().splitlines()], json.loads(pp.read_bytes())
    if fault == "missing_sell":
        tp.write_text(json.dumps(trades[0]))
    if fault == "duplicate_lot":
        pp.write_bytes(pp.read_bytes()*2)
    if fault == "wrong_fee":
        trades[0]["fee"] = 2
        tp.write_text("\n".join(map(json.dumps, trades)))
    if fault == "false_open":
        lot.update(status="open", exit_date=None)
        pp.write_text(json.dumps(lot))
    later = dt.date(2026, 12, 7)
    contents = {str(p.relative_to(tmp_path)):p.read_bytes() for p in [*reserve.source_paths(tmp_path,later),pp,tp]}
    event, = reserve.weekly(contents,later)["attribution_events"]
    assert event["status"] == "gap" and "costs" not in event


def test_priority_quoted_but_unallocated_and_late_policy_remain_distinct(tmp_path):
    files(tmp_path)
    posted(tmp_path)
    load = lambda path: json.loads(path.read_bytes())
    cp = consumption_path(tmp_path, DAY, reserve.PICK)
    rp = cp.with_suffix(".result.json")
    claim, result = load(cp), load(rp)
    cpick = claim["strategy_adjudication"]
    first, last = cpick["strategy_codes"]
    def reseal(data):
        return signed({k: v for k, v in data.items() if k != "receipt_sha256"})
    cpick = reseal({**cpick, "priority_target_weights": {first: .25, last: .25},
                    "rows": [{"code": c, "star_selected": True, "execution_restrictions": []} for c in (first,last)]})
    claim = reseal({**claim, "strategy_adjudication": cpick})
    dump(cp, claim)
    dump(rp, reseal({**result, "consumption_sha256": claim["receipt_sha256"],
                     "entry_source_failures": [{"code": last, "reason": "FIRST_MINUTE_HIGH_UNPROVEN"}]}))
    path, = (tmp_path / reserve.LIVE / "auto/runs").glob("*/*opening-high*.json")
    c = load(path)
    reserves = sorted(c["proofs"])
    order = [first, last, *reserves[1:]]
    proofs = {code: {**c["proofs"][first], "request": {"codes": ",".join(order)}} for code in order}
    original_quote = {"raw_quote": {"code": first, "tradeDate": DAY.replace("-", "")}}
    proofs[first]["observations"] = [original_quote]
    c["proofs"][first]["observations"] = [original_quote]
    def set_capture(prepared, preferred, ordered, rows):
        fields = {**c, "schema_version": "paper-opening-high-capture.v2", "capture_adjudication": prepared,
                  "adjudication_sha256": prepared["receipt_sha256"], "priority_codes": preferred,
                  "reserve_codes": reserves, "capture_codes": ordered, "proofs": rows}
        fields.pop("sha256")
        dump(path, signed(fields, "sha256", canonical_sha256))
    def read():
        contents = {str(p.relative_to(tmp_path)):p.read_bytes() for p in [*reserve.source_paths(tmp_path,AS_OF),
                    *(tmp_path / reserve.LIVE).glob("*.jsonl")]}
        return reserve.weekly(contents, AS_OF)
    set_capture(cpick,[first,last],order,proofs)
    view = read()
    day, = view["sessions"]
    assert day["priority_outside_capture"] == [] and day["priority_without_slot"] == [last]
    assert last in day["planned_without_observations"] and day["terminal_entry_source_failures"][0]["code"] == last
    assert view["attribution_events"][0]["comparison"] == "raised_original_seat"
    for key in (first, last):
        incomplete = {code: proof for code, proof in proofs.items() if code != key}
        set_capture(cpick,[first,last],order,incomplete)
        session, = read()["sessions"]
        if key == first:
            assert session["status"] == "gap"
        else:
            seat = next(s for s in session["seats"] if s["code"] == last)
            assert seat["in_cost_capture_list"] and not seat["has_returned_proof"]
    set_capture(cpick,[first,last],order,{**proofs, first: {**proofs[first], "observations": []}})
    assert read()["sessions"][0]["status"] == "gap"
    # A new priority at lock time does not retrospectively belong to the earlier capture judgment.
    prepared = reseal({**cpick,"strategy_codes":[first],"priority_target_weights":{first:.5},"rows":cpick["rows"][:1]})
    set_capture(prepared,[first],reserves,c["proofs"])
    day, = read()["sessions"]
    assert day["status"] == "observed" and day["priority_added_since_capture"] == [last]
    assert day["priority_outside_capture"] == [last]
    # A truly selected legal name silently omitted from that same judgment is a broken source contract.
    set_capture(cpick,[first],reserves,c["proofs"])
    assert read()["sessions"][0]["status"] == "gap"


def test_legacy_weekly_receipt_and_multiple_modes_keep_observable_seats(tmp_path):
    files(tmp_path, extra_mode=True)
    posted(tmp_path)
    contents = {str(p.relative_to(tmp_path)):p.read_bytes() for p in [*reserve.source_paths(tmp_path,AS_OF),
                *(tmp_path / reserve.LIVE).glob("*.jsonl")]}
    view = reserve.weekly(contents, AS_OF)
    day, = view["sessions"]
    assert day["status"] == "observed"
    a, b = day["seats"]
    assert a["source_modes"] == ["A", "C"] and a["sizing_reference_weight"] is None
    assert b["frozen_target_weight"] == .25
    event, = view["attribution_events"]
    assert event["status"] == "gap" and event["comparison"] == "unknown_priority_weight"

    old = {"sessions": [{"day": DAY, "status": "observed", "priority_count": 2, "priority_outside_capture": ["B"],
                         "weight_increases": ["A"], "terminal": "bought", "seats": [
                             {"name": "旧票", "code": "A", "frozen_target_weight": .25,
                              "allocated_target_weight_before_risk": .5, "paper_bought_shares": 100}]}],
           "attribution_events": [{"entry_date": DAY, "name": "旧票", "status": "gap", "reason": "旧原仓缺分录"}]}
    text = "\n".join(reserve.render(old))
    assert "25.0%→50.0%" in text and "旧回执未单列" in text and "旧原仓缺分录" in text
