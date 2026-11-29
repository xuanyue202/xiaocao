"""Read-only weekly audit of priority seats, opening cost coverage, and Paper B allocation."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.kol.publication import canonical_sha256
from xiaocao.live.book_b_workflow import eligible_buy_rows
from xiaocao.live.kol_policy import decision_sha256
from xiaocao.live.morning_bundle import snapshot_rows
from xiaocao.live.paper_decision_support import consumption_path
from xiaocao.live.trading_runner import frozen_rows_digest

START = dt.date(2026, 11, 30)
LIVE = Path("output/live")
CLOSED = Path("output/research/entry_clock_forward/closed_sessions")
PICK = "mode_exec_star"
OWNER = "xiaocao-daily-morning-execution"


def _days(start, as_of):
    return [(start + dt.timedelta(days=i)).isoformat() for i in range((as_of - start).days + 1)
            if (start + dt.timedelta(days=i)).weekday() < 5]


def _week(as_of):
    return _days(max(START, as_of - dt.timedelta(days=as_of.weekday())), as_of)


def source_paths(root: Path, as_of: dt.date):
    """Carry old funded dates forward; a small signed terminal indexes prior sessions."""
    current = set(_week(as_of))
    for day in _days(START, as_of):
        claim = consumption_path(root, day, PICK)
        terminal = claim.with_suffix(".result.json")
        for path in (claim, terminal, root / CLOSED / f"{day}.json"):
            if path.is_file():
                yield path
        if day not in current:
            try:
                if not json.loads(terminal.read_bytes())["entries"]:
                    continue
            except (OSError, ValueError, TypeError, KeyError):
                continue  # Frozen terminal validation below reports unknown coverage.
        consumer = root / LIVE / "morning_consumers" / f"paper-{day}.json"
        if consumer.is_file():
            yield consumer
        yield from (root / LIVE / "morning_bundles" / day).glob("*/original/snapshot.jsonl")
        for capture in (root / LIVE / "auto/runs").glob(f"{day.replace('-', '')}T*/paper-opening-high-{day}.json"):
            yield capture
            manifest = capture.parent / "manifest.json"
            if manifest.is_file():
                yield manifest


def _require(test, reason):
    if not test:
        raise ValueError(reason)


def _bound(row, field="receipt_sha256", hash_fn=decision_sha256):
    _require(row[field] == hash_fn({k: v for k, v in row.items() if k != field}), "原件内部校验失败")
    return row


def _index(rows, field="code"):
    values = {r[field]: r for r in rows}
    _require(len(values) == len(rows), "证券记录重复")
    return values


def _weight(value):
    _require(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1, "仓位字段无效")
    return value


def _shares(value):
    _require(type(value) is int and value >= 0 and value % 100 == 0, "股数字段无效")
    return value


def _original_terminal(load, day):
    path = consumption_path(Path(), day, PICK)
    claim = _bound(load(path))
    result = _bound(load(path.with_suffix(".result.json")))
    _require(claim["schema_version"] == "paper-policy-consumption.v1"
             and result["schema_version"] == "paper-policy-result.v1"
             and all((r["date"], r["runtime"], r["book"], r["pick"]) == (day, "paper", "B", PICK)
                     for r in (claim, result)) and result["consumption_sha256"] == claim["receipt_sha256"],
             "分配和买入终端绑定不符")
    entries = _index(result["entries"])
    _require(len(entries) == result["buy_count"] and result["status"] in {
        "bought", "no_buy", "source_blocked", "bought_source_blocked"}
        and bool(entries) == result["status"].startswith("bought"), "原消费终端成交数量不一致")
    return claim, result, entries


def _mode_return_lots(entries, day, result_sha, *, frozen=None, slots=None, snapshot_sha=None):
    """Compare a verified original purchase to cash only on a dated, signed prior return."""
    lots = []
    for code, entry in sorted(entries.items()):
        shares = entry.get("shares")
        valid_shares = type(shares) is int and shares > 0 and shares % 100 == 0
        approved = (slots or {}).get(code, {}).get("final_shares")
        matches = (frozen or {}).get(code, [])
        row = matches[0] if len(matches) == 1 else {}
        value = row.get("mode_return_raw")
        latest = row.get("mode_evidence_latest_date")
        window = row.get("mode_state_window")
        numeric = type(value) in (float, int) and math.isfinite(value)
        try:
            date = dt.date.fromisoformat(latest).isoformat()
        except (TypeError, ValueError):
            date = None
        decision, reason = "unknown", None
        if not valid_shares:
            reason = "invalid_terminal_shares"
        elif frozen is None:
            reason = "unverified_snapshot"
        elif type(approved) is not int or approved % 100 != 0 or approved < shares:
            reason = "unverified_approved_shares"
        elif len(matches) != 1 or not row.get("mode"):
            reason = "ambiguous_or_missing_mode"
        elif not numeric:
            reason = "missing_mode_return"
        elif not date or date != latest or date >= day:
            reason = "unproven_prior_evidence_date"
        elif type(window) is not int or window < 1:
            reason = "missing_mode_window"
        else:
            decision = "cash" if value <= 0 else "keep"
        lots.append({"entry_date": day, "code": code, "mode": row.get("mode"),
                     "paper_bought_shares": shares if valid_shares else None, "decision": decision, "reason": reason,
                     "mode_return_raw": value if numeric else None,
                     "mode_evidence_latest_date": latest, "mode_state_window": window,
                     "terminal_receipt_sha256": result_sha, "snapshot_raw_sha256": snapshot_sha})
    return lots


def observe_day(contents: dict[str, bytes], day: str) -> dict:
    refs = {}
    mode_return_lots = None

    def raw(path):
        key = str(path)
        value = contents[key]
        refs[key] = hashlib.sha256(value).hexdigest()
        return value

    def load(path):
        return json.loads(raw(path))

    try:
        calendar = CLOSED / f"{day}.json"
        if str(calendar) in contents:
            cp = consumption_path(Path(), day, PICK)
            _require(all(str(p) not in contents for p in (cp, cp.with_suffix(".result.json"))), "休市证明与当日消费冲突")
            closed = load(calendar)
            _require(closed["day"] == day and closed["exchange"] == "SSE" and closed["closed_rows"]
                     and all(str(r.get("calDate") or r.get("tradeDate")).replace("-", "") == day.replace("-", "")
                             and str(r.get("isOpen")).lower() in {"0", "false"} for r in closed["closed_rows"]),
                     "休市回执不完整")
            return {"day": day, "status": "exchange_closed", "sources": refs}

        claim, result, entries = _original_terminal(load, day)
        mode_return_lots = _mode_return_lots(entries, day, result["receipt_sha256"])
        consumer = load(LIVE / "morning_consumers" / f"paper-{day}.json")
        published = dt.datetime.fromisoformat(consumer["published_at"])
        _require(consumer["market_date"] == day and consumer["status"] == "ready" and published.tzinfo
                 and published.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() == day
                 and published.astimezone(ZoneInfo("Asia/Shanghai")).time() < dt.time(9, 30),
                 "盘前消费时点缺证")
        original = Path(consumer["snapshot_path"])
        rel = LIVE / "morning_bundles" / day / original.parent.parent.name / "original/snapshot.jsonl"
        _require(original.parts[-len(rel.parts):] == rel.parts, "快照路径与会话不符")
        data = raw(rel)
        signals = snapshot_rows(data, day)
        _require(refs[str(rel)] == consumer["snapshot_raw_sha256"] and len(signals) == consumer["snapshot_row_count"]
                 and frozen_rows_digest(signals) == consumer["snapshot_sha256"], "快照与盘前消费摘要不符")
        original_rows = [s for s in signals if s.get("book") == "B" and s.get("is_live") is True]
        frozen = {}
        for row in original_rows:
            frozen.setdefault(row["code"], []).append(row)
        stars = {s["code"] for s in eligible_buy_rows(original_rows)}
        _require(claim["snapshot_sha256"] == consumer["snapshot_raw_sha256"], "策略消费与盘前快照不符")
        adj = _bound(claim["strategy_adjudication"])
        _require(adj["schema_version"] == "book-b-adjudication.v1" and adj["runtime"] == "paper" and adj["book"] == "B" and adj["input_coverage"] == "complete_frozen_batch"
                 and adj["allocation_adapter"] == "ranked_eligible_reserve_pool_then_board_lots"
                 and set(adj["baseline_codes"]) == stars
                 and all(adj["freeze"][k] == consumer[k] for k in ("market_date", "strategy_run_id", "strategy_sha",
                          "snapshot_sha256", "snapshot_raw_sha256", "snapshot_row_count", "checkpoint_sha256")),
                 "原始策略判断与快照不符")
        priority = set(adj["strategy_codes"])
        slots = _index(claim["slots"])
        _require(entries.keys() <= slots.keys()
                 and set(claim["baseline_codes"]) == slots.keys()
                 and priority | slots.keys() <= frozen.keys(), "分配席位或成交分母不一致")
        mode_return_lots = _mode_return_lots(entries, day, result["receipt_sha256"],
                                             frozen=frozen, slots=slots, snapshot_sha=consumer["snapshot_raw_sha256"])
        files = [p for p in contents if Path(p).match(f"{LIVE}/auto/runs/*/paper-opening-high-{day}.json")]
        _require(len(files) == 1, "首分钟采价原件缺失或重复")
        capture_path = Path(files[0])
        capture = _bound(load(capture_path), "sha256", canonical_sha256)
        run = load(capture_path.parent / "manifest.json")
        binding = capture["binding"]
        schema = capture["schema_version"]
        _require(run["automation"] == "morning-execute" and run["market_date"] == day and run["run_id"] == capture_path.parent.name
                 and run["automation_id"] == binding["automation_id"] == OWNER and run["thread_id"] == binding["thread_id"]
                 and binding["thread_id"] and Path(binding["run_dir"]).name == run["run_id"]
                 and binding["checkpoint_sha256"] == consumer["checkpoint_sha256"]
                 and binding["snapshot_raw_sha256"] == consumer["snapshot_raw_sha256"]
                 and capture["date"] == day and schema in {"paper-opening-high-capture.v1", "paper-opening-high-capture.v2"},
                 "首分钟采价与原消费进程不符")
        proofs = capture["proofs"]
        captured = set(proofs)
        planned = captured
        new_capture = schema == "paper-opening-high-capture.v2"
        if new_capture:
            prepared = _bound(capture["capture_adjudication"])
            preferred, reserve, order = (capture[k] for k in ("priority_codes", "reserve_codes", "capture_codes"))
            planned = set(order)
            _require(prepared["receipt_sha256"] == capture["adjudication_sha256"]
                     and all(prepared[k] == adj[k] for k in ("schema_version", "freeze", "book", "runtime", "baseline_codes"))
                     and set(preferred) == {r["code"] for r in prepared["rows"] if r["star_selected"] and not r["execution_restrictions"]}
                     and len(reserve) <= 8 and len(set(reserve)) == len(reserve) and len(set(preferred)) == len(preferred)
                     and order == list(dict.fromkeys([*preferred, *reserve])) and captured <= planned,
                     "采价优先名单与原始判断不符")
        else:
            _require(capture["adjudication_sha256"] == adj["receipt_sha256"] and slots.keys() <= captured,
                     "首分钟采价与原消费判断不符")
        _require(all(p["binding"] == binding and
                     (p["request"]["codes"].split(",") == order if new_capture
                      else set(p["request"]["codes"].split(",")) == planned)
                     for p in proofs.values()), "采价计划证券与原始请求不符")
        _require(planned <= frozen.keys() and capture["observation_status"]
                 == ("eligible_cost_capture" if planned else "no_eligible_candidate"), "首分钟采价名单不一致")
        received = {code for code, proof in proofs.items() if any(
            obs.get("raw_quote", {}).get("code") == code
            and str(obs["raw_quote"].get("tradeDate")) == day.replace("-", "")
            for obs in proof.get("observations", [])
        )}
        target_weights = adj.get("priority_target_weights")
        if new_capture:
            _require(isinstance(target_weights, dict) and set(target_weights) == priority, "消费时优先席位权重缺失")
            _require(slots.keys() <= received, "已分配证券缺少原始同日采价")
        failures = result.get("entry_source_failures")
        _require(failures is None or isinstance(failures, list) and all(isinstance(f.get("code"), str) for f in failures),
                 "入场成本缺证清单无效")

        seats = []
        for code in sorted(stars | priority | slots.keys()):
            matches = frozen[code]
            s = matches[0]
            slot = slots.get(code)
            original_weight = s.get("mode_exec_target_weight")
            weight = _weight(original_weight) if len(matches) == 1 and (code in stars or original_weight is not None) else None
            sizing_weight = weight
            if new_capture and len(matches) == 1:
                value = target_weights.get(code, 0)
                sizing_weight = _weight(value) if value is not None else None
            allocated = _weight(slot["baseline_target_weight"]) if slot else None
            approved = _shares(slot["final_shares"]) if slot else 0
            bought = _shares(entries[code]["shares"]) if code in entries else 0
            _require(code not in entries or 0 < bought <= approved, "成交量无效或超出批准股数")
            seats.append({"code": code, "name": s.get("name"), "mode": s.get("mode") if len(matches) == 1 else None,
                          "source_modes": [m.get("mode") for m in matches],
                          "raw_candidate_rank": s.get("mode_exec_candidate_rank") if len(matches) == 1 else None,
                          "original_star": code in stars, "consumer_priority": code in priority,
                          "in_cost_capture_list": code in planned, "has_returned_proof": code in captured,
                          "frozen_target_weight": weight, "sizing_reference_weight": sizing_weight,
                          "allocated_target_weight_before_risk": allocated,
                          "allocated_shares_before_risk": _shares(slot["baseline_shares"]) if slot else 0,
                          "approved_shares": approved, "paper_bought_shares": bought})
        return {"day": day, "status": "source_blocked" if "source_blocked" in result["status"] else "observed",
                "mode_return_lots": mode_return_lots,
                "priority_count": len(priority), "capture_codes": order if new_capture else sorted(captured), "seats": seats,
                "priority_outside_capture": sorted(priority - planned),
                "capture_priority_codes": preferred if new_capture else None,
                "priority_added_since_capture": sorted(priority - set(prepared["strategy_codes"])) if new_capture else None,
                "planned_without_observations": sorted(planned - received),
                "terminal_entry_source_failures": failures,
                "priority_without_slot": sorted(priority - slots.keys()),
                "priority_with_slot_unfilled": sorted((priority & slots.keys()) - entries.keys()),
                "weight_increases": [r["code"] for r in seats if r["sizing_reference_weight"] is not None
                                     and r["allocated_target_weight_before_risk"] is not None
                                     and r["allocated_target_weight_before_risk"] > r["sizing_reference_weight"] + 1e-8],
                "allocation_reason": claim.get("reason"), "terminal": result["status"], "sources": refs}
    except (KeyError, ValueError, OSError, TypeError, AttributeError, ArithmeticError) as exc:
        gap = {"day": day, "status": "gap", "reason": str(exc), "sources": refs}
        if mode_return_lots is not None:
            gap["mode_return_lots"] = mode_return_lots
        return gap


ERRORS = (KeyError, ValueError, OSError, TypeError, AttributeError, ArithmeticError)
COST_BP = {"normal": 5, "stress": 15}


def _number(value):
    n = Decimal(str(value))
    _require(n.is_finite(), "金额无效")
    return n


def _fen(amount):
    return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _cash(gross, buy, bp):
    if not gross:
        return 0
    fees = max(500, _fen(gross * Decimal(".0003"))) + _fen(gross * Decimal(".00001"))
    impact = _fen(gross * bp / 10000)
    return _fen(gross) + fees + impact if buy else _fen(gross) - fees - impact - _fen(gross * Decimal(".0005"))


def _one(rows, message):
    _require(len(rows) == 1, message)
    return rows[0]


def _posted(row, price_key, qty):
    _require(_shares(row["shares"]) == qty, "原仓与分录股数不符")
    gross, fee = _number(row["gross_notional"]), _number(row["fee"])
    _require(gross > 0 and fee >= 0 and abs(gross / qty - _number(row[price_key])) <= Decimal(".00005"),
             "原分录毛额、价格或手续费不符")
    return gross, fee


def _lot_economics(lot, pos, trades, day, as_of, seat, slot, entry, budget, scale):
    code, qty = seat["code"], seat["paper_bought_shares"]
    _require(lot["status"] in {"open", "closed"} and _shares(lot["shares"]) == qty, "持仓状态或股数不明")
    end = lot.get("exit_date")
    if lot["status"] == "closed":
        _require(end and dt.date.fromisoformat(end) > dt.date.fromisoformat(day), "原仓退出日期不明")
    else:
        _require(not end, "未平仓记录含退出日期")
    closed = bool(end and end <= as_of)
    until = end if closed else as_of
    # Sell rows have no original lot ID. A shared holding interval would make their attribution ambiguous.
    for other in pos:
        if other is not lot and other.get("book") == "B" and other.get("code") == code:
            _require(other["entry_date"] > until or (other.get("exit_date") and other["exit_date"] < day),
                     "同一证券持仓区间交叠，无法唯一归属")
    moves = [t for t in trades if t.get("book") == "B" and t.get("code") == code and day <= t["date"] <= until]
    buy = _one([t for t in moves if t["side"] == "BUY"], "买入分录缺失或重复")
    _require(buy["date"] == day and buy["source"] == lot["source"] and
             _number(buy["price"]) == _number(entry["price"]) == _number(lot["entry_price"]),
             "原仓与签名终端买入不符")
    gross, fee = _posted(buy, "price", qty)
    _require(gross == _number(lot["gross_notional"]) == _number(slot["gross_notional"])
             and fee == _number(lot["entry_fee"]) == _number(entry["entry_fee"]) == _number(slot["entry_fee"])
             and gross + fee == _number(lot["entry_cash_out"]) == _number(entry["entry_cash_out"]) == _number(slot["entry_cash_out"]),
             "分录、原仓和签名消费买入资金不符")
    sold = [t for t in moves if t["side"] == "SELL"]
    exit_gross = None
    posted = {"entry_debit_cents": _fen(gross + fee), "entry_fee_cents": _fen(fee)}
    if closed:
        sell = _one(sold, "平仓卖出分录缺失或重复")
        exit_gross, exit_fee = _posted(sell, "price", qty)
        proceeds = exit_gross - exit_fee
        _require(sell["date"] == end and _number(sell["price"]) == _number(lot["exit_price"])
                 and exit_fee == _number(lot["exit_fee"]) and proceeds == _number(lot["exit_cash_in"])
                 and proceeds - gross - fee == _number(lot["realized_pnl"]) == _number(sell["realized_pnl"]),
                 "原仓与卖出分录资金不符")
        posted.update(exit_credit_cents=_fen(proceeds), exit_fee_cents=_fen(exit_fee),
                      net_pnl_cents=_fen(proceeds - gross - fee))
    else:
        _require(not sold, "原仓与卖出分录状态冲突")
    costs = {}
    for label, bp in COST_BP.items():
        unit = gross / qty
        baseline = min(seat["allocated_shares_before_risk"], int(budget / (100 * unit)) * 100)
        while baseline and _cash(unit * baseline, True, bp) > _fen(budget):
            baseline -= 100
        # Paper applies the original scale to whole baseline lots and floors a second time.
        capped = min(qty, math.floor(baseline * float(scale) / 100) * 100)
        original_cash, capped_cash = _cash(gross, True, bp), _cash(unit * capped, True, bp)
        path = {"original_shares": qty, "capped_shares": capped, "capped_shares_before_risk": baseline,
                "original_debit_cents": original_cash,
                "capped_debit_cents": capped_cash, "cash_retained_cents": original_cash - capped_cash}
        if closed:
            original_pnl = _cash(exit_gross, False, bp) - original_cash
            capped_pnl = _cash(exit_gross * capped / qty, False, bp) - capped_cash
            path.update(original_net_pnl_cents=original_pnl, capped_net_pnl_cents=capped_pnl,
                        capped_minus_original_cents=capped_pnl - original_pnl)
        costs[label] = path
    return {"status": "closed" if closed else "open", "exit_date": end if closed else None, "posted": posted,
            "frozen_budget_before_risk_cents": _fen(budget), "costs": costs}


def _attribution(contents, sessions, as_of):
    eligible = [(day, r) for day in sessions if day.get("priority_without_slot") for r in day["seats"]
                if r["paper_bought_shares"] and (r["code"] in day["weight_increases"] or r["sizing_reference_weight"] is None)]
    if not eligible:
        return [], {}
    ledgers, refs, error = [], {}, None
    for name in ("positions.jsonl", "paper_trades.jsonl"):
        path = str(LIVE / name)
        try:
            raw = contents[path]
            refs[path] = hashlib.sha256(raw).hexdigest()
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
            _require(all(isinstance(r, dict) for r in rows), "账本格式错误")
            ledgers.append(rows)
        except ERRORS as exc:
            error = str(exc)
    events = []
    for day, seat in eligible:
        date, code = day["day"], seat["code"]
        event = {"entry_date": date, "code": code, "name": seat["name"], "sources": day["sources"],
                 "omitted_codes": day["priority_without_slot"], "outside_capture": day["priority_outside_capture"],
                 "paper_bought_shares": seat["paper_bought_shares"], "frozen_target_weight": seat["frozen_target_weight"],
                 "sizing_reference_weight": seat["sizing_reference_weight"],
                 "comparison": ("unknown_priority_weight" if seat["sizing_reference_weight"] is None else
                                "reserve_replacement" if seat["sizing_reference_weight"] == 0 else "raised_original_seat")}
        try:
            claim, _, entries = _original_terminal(lambda path: json.loads(contents[str(path)]), date)
            slot = _index(claim["slots"])[code]
            risk = _bound(claim["risk_receipt"])
            value = risk["valuation"]
            scale = _number(_weight(slot["effective_scale"]))
            _require(seat["approved_shares"] == math.floor(seat["allocated_shares_before_risk"] * float(scale) / 100) * 100,
                     "原审批股数与风控整手计算不符")
            _require(slot["risk_receipt_sha256"] == risk["receipt_sha256"] and
                     risk["account_id"] == value["account_id"] == "paper:B" and risk["book"] == "B"
                     and risk["runtime"] == "paper" and value["account_equation_reconciled"] is True,
                     "原资金及风控绑定缺证")
            settled_nav = _number(value["initial_capital"]) + _number(value["realized_pnl"])
            _require(settled_nav > 0, "原策略分配资金无效")
            _require(seat["sizing_reference_weight"] is not None, "已买席位的原优先权重缺失")
            frozen_weight = _number(seat["sizing_reference_weight"])
            final_weight = _number(seat["allocated_target_weight_before_risk"]) * scale
            event.update(approved_target_weight=float(final_weight), original_scale=float(scale),
                         original_settled_nav_cents=_fen(settled_nav))
            _require(error is None, error)
            positions, trades = ledgers
            lot = _one([p for p in positions if (p.get("book"), p.get("source"), p.get("entry_date"), p.get("code"))
                        == ("B", "auto:" + PICK, date, code)], "原账本持仓缺失或重复")
            _require(abs(_number(lot["mode_exec_target_weight"]) - final_weight) <= Decimal("0.00000001"),
                     "已入账权重与原审批不符")
            event.update(_lot_economics(lot, positions, trades, date, as_of, seat, slot, entries[code],
                                        settled_nav * frozen_weight, scale))
        except ERRORS as exc:
            event.update(status="gap", reason=str(exc))
        events.append(event)
    return events, refs


def weekly(contents, as_of):
    current = _week(as_of)
    sessions, funded, gaps = [], [], []
    mode_return_lots, mode_return_gaps = [], []
    for day in _days(START, as_of):
        if day not in current and str(CLOSED / f"{day}.json") not in contents:
            try:
                _, _, entries = _original_terminal(lambda path: json.loads(contents[str(path)]), day)
                if not entries:
                    continue
            except ERRORS as exc:
                gaps.append({"day": day, "reason": str(exc)})
                mode_return_gaps.append({"day": day, "reason": str(exc)})
                continue
        observed = observe_day(contents, day)
        mode_return_lots.extend(observed.get("mode_return_lots", []))
        if observed["status"] == "gap" and "mode_return_lots" not in observed:
            mode_return_gaps.append({"day": day, "reason": observed["reason"]})
        if day in current:
            sessions.append(observed)
        if observed["status"] == "gap":
            gaps.append({"day": day, "reason": observed["reason"]})
        else:
            funded.append(observed)
    events, refs = _attribution(contents, funded, as_of.isoformat())
    return {"sessions": sessions, "attribution_events": events, "event_screen_gaps": gaps, "ledger_sources": refs,
            "mode_return_lots": mode_return_lots, "mode_return_screen_gaps": mode_return_gaps,
            "first_session": START.isoformat(), "authority": 0}


def render(report):
    sessions = (report or {}).get("sessions", [])
    if not sessions:
        return []
    lines = ["", "### Paper B 盘前席位、首分钟采价与集中度", ""]
    for day in sessions:
        if day["status"] == "gap":
            lines.append(f"- {day['day']} 取证缺口 {day['reason']}。")
        elif day["status"] == "exchange_closed":
            lines.append(f"- {day['day']} 交易所休市。")
        else:
            omitted = "、".join(day["priority_outside_capture"]) or "无"
            unallocated = ("、".join(day["priority_without_slot"]) or "无") if "priority_without_slot" in day else "旧回执未单列"
            increases = []
            for r in day["seats"]:
                if r["code"] in day["weight_increases"]:
                    source_weight = r.get("sizing_reference_weight", r["frozen_target_weight"])
                    increases.append(f"{r['name'] or r['code']} {source_weight:.1%}→"
                                     f"{r['allocated_target_weight_before_risk']:.1%}，实际买入 {r['paper_bought_shares']} 股")
            lines.append(f"- {day['day']} 消费判断优先 {day['priority_count']} 席，采价名单外 {omitted}，"
                         f"未获分配 {unallocated}，风控前目标权重增加 {'、'.join(increases) or '无'}。原终端 {day['terminal']}。")
            if day.get("capture_priority_codes") is not None:
                unread = "、".join(day["planned_without_observations"]) or "无"
                failures = day["terminal_entry_source_failures"]
                failed = ("、".join(r["code"] for r in failures) or "无") if failures is not None else "未单列"
                lines.append(f"  采价时优先 {len(day['capture_priority_codes'])} 只，计划内未收到边界报价 {unread}。"
                             f"原终端报告入场成本缺证 {failed}。")
    if "mode_return_lots" in report:
        lots = report["mode_return_lots"]
        def list_lots(decision):
            return "、".join(f"{r['entry_date']} {r['code']}（{r['paper_bought_shares'] or '数量待核'} 股）"
                             for r in lots if r["decision"] == decision) or "无"
        lines.append(f"- 累计买入 {len(lots)} 笔，按原模式历史净回报 ≤0 转现金对照 {list_lots('cash')}。"
                     f"缺证据按原买入 {list_lots('unknown')}。"
                     f"另有 {len(report.get('mode_return_screen_gaps', []))} 天未核齐原始买入。")
    events = report.get("attribution_events", [])
    lines.append(f"- 自 {report.get('first_session', START.isoformat())} 跟踪漏席且实买加重的原仓，"
                 f"共 {len(events)} 条待核或已核记录，另有 {len(report.get('event_screen_gaps', []))} 个日期筛查缺证。"
                 "按原冻结权重及原风控封顶，每条独立核算余款留现金与原量的差额。")
    for event in events:
        label = {"reserve_replacement": "放弃候补", "raised_original_seat": "限制额外加仓",
                 "unknown_priority_weight": "原优先权重缺证"}.get(event.get("comparison"), "原回执对照")
        who = f"{event['entry_date']} {event['name'] or event['code']}（{label}）"
        if event["status"] == "gap":
            lines.append(f"- {who} 原仓归因缺证 {event['reason']}。")
            continue
        values = []
        for label, cost in event["costs"].items():
            text = (f"{'正常' if label == 'normal' else '压力'} {cost['original_shares']}→{cost['capped_shares']} 股，"
                    f"余款 {cost['cash_retained_cents']/100:,.2f} 元")
            if event["status"] == "closed":
                text += f"，封顶相对原量净差 {cost['capped_minus_original_cents']/100:+,.2f} 元"
            values.append(text)
        end = f"原仓 {event['exit_date']} 平仓" if event["status"] == "closed" else "原仓仍在跟踪"
        lines.append(f"- {who} {end}。{'；'.join(values)}。")
    return lines
