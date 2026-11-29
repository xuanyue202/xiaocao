"""Weekly research accounting for the dated 2026-11-29 protocol; no trading authority."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from copy import deepcopy
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.research.entry_clock import COSTS, ClosingMarket, cash_effect, cents

START = "2026-11-30"
PROTOCOL = "docs/research/2026-11-29-batch-and-entry-followup.md"
DAY_PAIR = "output/research/entry_clock_forward/day_limit_pair/"
ARMS = {
    "whole_order": ("unsplit", "split", "remainder_cash"),
    "batch_app": ("original", "multi_signal_half", "uniform_half"),
    "batch_paper": ("original", "multi_signal_half", "uniform_half"),
}
TITLES = {"whole_order": "APP 原单拆时三臂", "batch_app": "APP 多信号仓位",
          "batch_paper": "Paper B 多信号仓位", "kelai": "克来机电 700 股", "jindan": "金丹科技 400 股"}
# Registered purchase basis in CENTS, including entry fees. Jindan stress was
# reconstructed from its frozen 09:46 price, volume, pre-trade NAV and original rule.
LEGACY = {
    "kelai": ("603960.XSHG", 700, 1464546, 1466647, "output/research/relay_walkdown_20261128/books.json",
              "a2d525fada3be2d63fb35fdc055f9a6c6814d33032394b3878b2e740c59b41f7"),
    "jindan": ("300829.XSHE", 400, 1280928, 1282928, "output/research/return_review_20261128/second_look.json",
               "719fa487cc1a183444065018f5f194b71888ccc653c9eab53469c9e4b629b68e"),
}


def _legacy_start():
    return {name: {cost: {"remaining": shares, "remaining_basis_cents": basis, "sales": []}
                   for cost, basis in (("normal", normal), ("stress", stress))}
            for name, (_, shares, normal, stress, _, _) in LEGACY.items()}


def historical_targets(prior: dict | None, day: str) -> set[str]:
    if day < START:
        return set()
    lots = prior["lots"] if prior else _legacy_start()
    return {LEGACY[name][0] for name, costs in lots.items() if any(r["remaining"] and not r.get("first_gap") for r in costs.values())}


def _legacy_sell_capacity(day, quote, guard, conditions):
    """Only for reproducing already frozen v1 research records."""
    if not quote or not guard:
        raise ValueError("closing price, volume or dated close guard missing")
    qty, price, down = float(quote["vol"]), float(quote["trade"]), float(guard["down"])
    stamp = dt.datetime.fromisoformat(guard["quote_at"])
    if stamp.tzinfo is None:
        raise ValueError("close guard timezone missing")
    stamp = stamp.astimezone(ZoneInfo("Asia/Shanghai"))
    if (not all(math.isfinite(v) for v in (qty, price, down)) or qty < 0 or min(price, down) <= 0
            or price < down or stamp.date().isoformat() != day or not "1500" <= stamp.strftime("%H%M") <= "1510"):
        raise ValueError("invalid dated close price, volume or guard")
    capacity = qty * conditions["volume_fraction"]
    if price <= down + 0.001:
        bid = guard.get("bid_shares")
        if bid is None or not math.isfinite(float(bid)) or bid < 0 or stamp.strftime("%H%M") != "1500":
            raise ValueError("closing bid at limit down unknown")
        capacity = min(capacity, bid)
    return price, down, 100 * int(capacity // 100)


def historical_observation(prior: dict | None, day: str, closing: dict, guards: dict, missing: list, *, evidence_version=2) -> dict:
    """Apply the first proven sellable close to two old positions in a separate ledger."""
    if day < START or (prior and day <= prior["day"]):
        raise ValueError("historical settlement dates must advance from 2026-11-30")
    lots = deepcopy(prior["lots"]) if prior else _legacy_start()
    earlier = prior["day"] if prior else "2026-11-29"
    skipped = sorted(d for d in missing if isinstance(d, str) and earlier < d < day and d >= START)
    if prior is None and day > START:
        skipped = [START]
    expected = skipped[0] if skipped else day
    for name, legs in lots.items():
        code = LEGACY[name][0]
        for cost, leg in legs.items():
            if not leg["remaining"] or leg.get("first_gap"):
                continue
            try:
                if day != expected:
                    raise ValueError("earliest eligible session unverified: " + expected)
                if evidence_version == 1:
                    price, down, capacity = _legacy_sell_capacity(day, closing.get(code), guards.get(code), COSTS[cost])
                else:
                    market = ClosingMarket.from_evidence(code, day, closing.get(code), guards.get(code))
                    price, down, capacity = market.price, market.lower, market.capacity(guards[code], COSTS[cost])
            except (KeyError, TypeError, ValueError) as exc:
                leg["first_gap"] = {"day": expected, "reason": str(exc),
                                    "source_gaps": [str(g) for g in missing if code in str(g)]}
                continue
            n = min(leg["remaining"], capacity)
            if not n:
                leg["last_deferred"] = day
                continue
            friction = {}
            if name == "kelai":
                px = max(down, round(price * (1 - COSTS[cost]["sell_bp"] / 10000), 2))
                proceeds, fee = cash_effect(n, px, False)
            else:
                # Preserve second_look.py's net-proceeds formula, with the
                # dated protocol's additional proof of liquidity/remaining quantity.
                px = price * (1 - COSTS[cost]["sell_bp"] / 10000)
                proceeds = round(round(n * price * .9999 * (.998 if cost == "stress" else 1), 2) * 100)
                if evidence_version == 1:
                    fee = round(n * px * 100) - proceeds
                else:
                    # Impact is a cash charge in this historical model. Keep the
                    # marked sale at the observed exchange price, even at its floor.
                    px = price
                    gross = cents(n * price)
                    fee = gross - cents(n * price * .9999)
                    friction = {"impact_cents": gross - fee - proceeds}
            basis = (leg["remaining_basis_cents"] * n + leg["remaining"] // 2) // leg["remaining"]
            leg["sales"].append(dict(day=day, shares=n, price=px, fee_cents=fee, proceeds_cents=proceeds,
                                     basis_cents=basis, net_cents=proceeds - basis, **friction))
            leg["remaining"] -= n
            leg["remaining_basis_cents"] -= basis
    result = {"day": day, "authority": 0, "lots": lots}
    if evidence_version != 1:
        result["closing_evidence_version"] = evidence_version
    return result


def _frozen(file):
    raw = Path(file["snapshot_path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != file["sha256"]:
        raise ValueError("weekly strategy follow-up frozen source checksum mismatch")
    return raw


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _review_row(answers, name, today):
    row = answers.get(name) or {}
    if not all(_text(row.get(k)) for k in ("summary", "owner", "next_review")):
        raise ValueError(f"weekly strategy follow-up {name} needs summary, owner and next_review")
    if dt.date.fromisoformat(row["next_review"]) <= today:
        raise ValueError(f"weekly strategy follow-up {name} needs a future next_review")
    return row


def _legacy_week(inventory, today):
    prior = None
    sources = {}
    last_day = None
    previous = None
    for path, file in sorted(inventory.items()):
        if not path.startswith(DAY_PAIR) or not path.endswith(".close.json"):
            continue
        day = Path(path).name.removesuffix(".close.json")
        if not START <= day <= today:
            continue
        if not historical_targets(prior, day):
            break
        record = json.loads(_frozen(file))
        unsigned = {k: v for k, v in record.items() if k != "receipt_sha256"}
        digest = hashlib.sha256(json.dumps(unsigned, ensure_ascii=False, sort_keys=True,
                                           separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        if record.get("day") != day or record.get("protocol") != "app-day-limit-pair-v1" or record.get("receipt_sha256") != digest:
            break
        if record.get("prior_sha256") != previous:
            break
        saved = record.get("historical_20261127") or {}
        quotes = saved.get("quote_evidence") or {}
        if not all(isinstance(quotes.get(k), dict) for k in ("close", "guard", "source_errors")):
            break
        version = saved.get("closing_evidence_version", 1)
        if version not in (1, 2):
            break
        rebuilt = historical_observation(prior, day, quotes["close"], quotes["guard"],
                                         record.get("historical_gaps", []), evidence_version=version)
        if {k: v for k, v in saved.items() if k != "quote_evidence"} != rebuilt:
            break
        prior = rebuilt
        previous = file["sha256"]
        sources[path] = file["sha256"]
        last_day = day
    return prior, sources, last_day


def _resolve(ref, files, cache):
    path = ref.get("path")
    item = files.get(path)
    pointer = ref.get("locator")
    if not item or item["sha256"] != ref.get("sha256") or not isinstance(pointer, str):
        raise ValueError("strategy follow-up needs a frozen original and JSON Pointer")
    if path not in cache:
        raw = _frozen(item)
        cache[path] = [json.loads(l) for l in raw.splitlines() if l] if path.endswith(".jsonl") else json.loads(raw)
    node = cache[path]
    if pointer:
        if not pointer.startswith("/"):
            raise ValueError("strategy follow-up locator must be a JSON Pointer")
        try:
            for part in pointer[1:].split("/"):
                key = part.replace("~1", "/").replace("~0", "~")
                node = node[int(key)] if isinstance(node, list) and key.isdecimal() else node[key]
        except (IndexError, KeyError, TypeError) as exc:
            raise ValueError("strategy follow-up frozen row unavailable") from exc
    if not isinstance(node, dict):
        raise ValueError("strategy follow-up locator must select a specific original record")
    return node


def _audit_pairs(study, cost, leg, files, cache, date):
    arms = ARMS[study]
    pairs = leg.get("pairs") or []
    if not pairs or not isinstance(pairs, list):
        raise ValueError(f"weekly {study}/{cost} needs per-position calculations")
    totals = dict.fromkeys(arms, 0)
    keys = set()
    fee_bases = {arm: set() for arm in arms}
    for pair in pairs:
        day, code, item = (pair.get(k) for k in ("entry_date", "code", "lot_id"))
        if not all(_text(k) for k in (day, code, item)) or not START <= day <= date or item in keys:
            raise ValueError("strategy follow-up duplicate or invalid dated lot")
        dt.date.fromisoformat(day)
        keys.add(item)
        if type(pair.get("capital_cents")) is not int or pair["capital_cents"] <= 0:
            raise ValueError("strategy follow-up each pair needs its common capital")
        originals = pair.get("sources") or []
        paths = []
        observed_size = None
        picked = []
        for ref in originals:
            node = _resolve(ref, files, cache)
            body = json.dumps(node, ensure_ascii=False)
            if code not in body or day not in (ref["path"] + body) and item not in body:
                raise ValueError("strategy follow-up original record does not bind the lot/code/date")
            path = ref["path"]
            paths.append(path)
            if study == "whole_order" and "/assignments/" in path:
                ticket = (node.get("original") or {}).get("plan") or node
                if ticket.get("trade_date")==day and ticket.get("code")==code:
                    observed_size=ticket.get("shares")
            elif study=="batch_app" and "/plan_intents/" in path:
                ticket = node.get("plan") or node
                if ticket.get("trade_date")==day and ticket.get("code")==code and ticket.get("side")=="BUY":
                    observed_size=ticket.get("shares")
            elif study=="batch_paper" and path=="output/live/paper_trades.jsonl" and node.get("side")=="BUY" and node.get("date")==day:
                observed_size=node.get("shares")
                picked.append(node)
            if path=="output/live/signal_snapshots.jsonl":
                picked.append(node)
        app = "output/live/book_b_live_execution/"
        required = {
            "whole_order": [(app+"entry_clock_pilot/assignments/",), (DAY_PAIR+"split_evidence/", app+"events.jsonl")],
            "batch_app": [("output/live/signal_snapshots.jsonl",), (app+"plan_intents/",),
                          (app+"book_b_ownership_evidence.jsonl", app+"events.jsonl")],
            "batch_paper": [("output/live/signal_snapshots.jsonl",), ("output/live/paper_trades.jsonl", "output/live/positions.jsonl")],
        }
        if any(not any(path.startswith(group) for path in paths) for group in required[study]):
            raise ValueError("strategy follow-up missing independent selection, order or execution evidence")
        if type(observed_size) is not int or observed_size<=0 or observed_size%100 or (study=="whole_order" and observed_size<200):
            raise ValueError("strategy follow-up missing approved original shares or Paper confirmed-fill proxy")
        amounts = pair.get("arms") or {}
        if set(amounts) != set(arms):
            raise ValueError("strategy follow-up incomplete matched arms")
        for arm, flows in amounts.items():
            for key in ("bought", "sold", "purchase_cents", "proceeds_cents", "fees_cents"):
                if type(flows.get(key)) is not int or flows[key] < 0:
                    raise ValueError("strategy follow-up requires nonnegative integer shares and cash flows")
            ceiling = observed_size
            if arm=="remainder_cash":
                ceiling -= 100
            elif arm in {"multi_signal_half", "uniform_half"}:
                if arm=="uniform_half" or _count_selected(study,day,cache["output/live/signal_snapshots.jsonl"],picked,cache) >= 2:
                    ceiling=observed_size//200*100
            if (flows["bought"] > ceiling or flows["bought"] != flows["sold"] or flows["bought"] % 100
                    or bool(flows["bought"]) != bool(flows["purchase_cents"])
                    or bool(flows["sold"]) != bool(flows["proceeds_cents"])
                    or flows["purchase_cents"] > pair["capital_cents"]):
                raise ValueError("strategy follow-up matched result requires closed lots and same budget")
            refs = flows.get("confirmed_fees") or []
            if refs and (cost!="normal" or study=="batch_paper" or arm not in {"split","original"}):
                raise ValueError("counterfactual arms cannot use confirmed fees")
            counts = {"BUY": 0, "SELL": 0}
            confirmed = 0
            events = set()
            for ref in refs:
                node = _resolve(ref, files, cache)
                side, eid = node.get("side"), node.get("source_event_id")
                if (not ref["path"].startswith((DAY_PAIR+"split_evidence/","output/live/book_b_live_execution/"))
                        or side not in counts or not _text(eid) or eid in events or node.get("code")!=code
                        or item not in json.dumps(node,ensure_ascii=False)
                        or type(node.get("shares")) is not int or node["shares"]<=0
                        or not isinstance(node.get("actual_fee"),(float,int)) or isinstance(node["actual_fee"],bool)
                        or not math.isfinite(node["actual_fee"]) or node["actual_fee"]<0):
                    raise ValueError("strategy follow-up actual fee requires a unique confirmed fill identity")
                events.add(eid)
                counts[side] += node["shares"]
                confirmed += cents(node["actual_fee"])
            if (confirmed > flows["fees_cents"] or counts["BUY"]>flows["bought"] or counts["SELL"]>flows["sold"]):
                raise ValueError("strategy follow-up confirmed fees or share counts exceed submitted fills")
            exact = refs and counts["BUY"]==flows["bought"] and counts["SELL"]==flows["sold"] and confirmed==flows["fees_cents"]
            fee_bases[arm].add("provider_confirmed" if exact else "mixed" if refs else "estimated")
            totals[arm] += flows["proceeds_cents"] - flows["purchase_cents"] - flows["fees_cents"]
    fees = leg.get("fee_basis") or {}
    if set(fees) != set(arms) or leg.get("net_cents") != totals or type(leg.get("matured")) is not int or leg["matured"] != len(keys):
        raise ValueError("strategy follow-up arm totals or denominator differ from the submitted matched lot calculations")
    for arm, observations in fee_bases.items():
        expected = next(iter(observations)) if len(observations)==1 else "mixed"
        if fees[arm] != expected:
            raise ValueError("strategy follow-up fee label differs from verified fee evidence")


def _count_selected(study, day, snapshot, evidence, cache):
    rows = [r for r in snapshot if r.get("date")==day and r.get("book")=="B" and r.get("is_live") is True]
    if (not rows or len({r.get("code") for r in rows})!=len(rows)
            or len({r.get("captured_at") for r in rows})!=1 or
            any(str(r.get("captured_at",""))[:10]!=day or str(r.get("captured_at",""))[11:16]>="09:30" for r in rows)):
        raise ValueError("strategy follow-up original pre-open selection missing or duplicated")
    def local_time(value):
        stamp = dt.datetime.fromisoformat(value)
        china = ZoneInfo("Asia/Shanghai")
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=china)).astimezone(china)

    times = []
    if study == "batch_app":
        for path, node in cache.items():
            if "/plan_intents/" not in path:
                continue
            plan = node.get("plan", node)
            if plan.get("side")=="BUY" and plan.get("trade_date")==day:
                times.append(local_time(plan["created_at"]))
    else:
        for trade in cache.get("output/live/paper_trades.jsonl",[]):
            if trade.get("book")=="B" and trade.get("side")=="BUY" and trade.get("date")==day:
                times.append(local_time(trade["ts"]))
    if times and local_time(rows[0]["captured_at"]) > min(times):
        raise ValueError("strategy follow-up signal snapshot after first original order or fill")
    route = "mode_exec_star"
    if study == "batch_paper":
        proven = {r.get("source") for r in evidence} & {"auto:vb_star","auto:mode_exec_star"}
        if len(proven)==1:
            route=proven.pop().removeprefix("auto:")
        else:
            # If the exact Paper route is unavailable, only equal counts across both routes support a decision.
            vb=sum(r.get("vb_star") is True for r in rows)
            if any(not isinstance(r.get("vb_star"),bool) for r in rows) or vb!=sum(r.get(route) is True for r in rows):
                raise ValueError("strategy follow-up Paper selection route unknown")
    if any(not isinstance(r.get(route),bool) for r in rows):
        raise ValueError("strategy follow-up original star missing")
    return sum(r[route] for r in rows if study!="batch_app" or not (
        r["code"].endswith(".BJSE") or r["code"].startswith(("688","689"))))


def _no_opportunities(study, leg, files, cache, date):
    dates = leg.get("sessions")
    week_start = max(dt.date.fromisoformat(START), date - dt.timedelta(days=6))
    weekdays = [week_start + dt.timedelta(days=i) for i in range((date-week_start).days+1)]
    expected = []
    for day in weekdays:
        if day.weekday() >= 5:
            continue
        key = day.isoformat()
        holiday = files.get("output/research/entry_clock_forward/closed_sessions/"+key+".json")
        if holiday:
            proof = json.loads(_frozen(holiday))
            rows = proof.get("closed_rows") or []
            if proof.get("day")==key and proof.get("exchange")=="SSE" and rows and all(
                    str(r.get("calDate") or r.get("tradeDate")).replace("-","")==key.replace("-","")
                    and str(r.get("isOpen")).lower() in {"0","false"} for r in rows):
                continue
        expected.append(key)
    if dates != expected or set(leg) != {"no_opportunity", "sessions"}:
        raise ValueError("strategy follow-up verified zero must cover all trading sessions in this week")
    for day in dates:
        if study == "whole_order":
            path = DAY_PAIR+day+".close.json"
            row = files.get(path)
            rec = json.loads(_frozen(row)) if row else {}
            if (rec.get("day")!=day or rec.get("protocol")!="app-day-limit-pair-v1"
                    or not isinstance(rec.get("split_trials"),dict) or day in rec["split_trials"]
                    or "output/live/book_b_live_execution/entry_clock_pilot/assignments/"+day+".json" in files):
                raise ValueError("strategy follow-up missing proof of no new APP split assignment")
        else:
            path = "output/live/signal_snapshots.jsonl"
            if path not in files:
                raise ValueError("strategy follow-up missing original signal collection")
            if path not in cache:
                cache[path] = [json.loads(l) for l in _frozen(files[path]).splitlines() if l]
            if _count_selected(study,day,cache[path],[],cache)>0:
                raise ValueError("strategy follow-up a selected stock still requires the uniform-half control")


def weekly_state(plan):
    """Validate before writes and return the independently labeled weekly ledger payload."""
    date = plan["date"]
    if date < START:
        return None
    today = dt.date.fromisoformat(date)
    evidence = plan.get("data_evidence_review") or {}
    manifest = evidence.get("input_manifest") or {}
    answers = plan.get("strategy_followup_responses") or {}
    if not manifest.get("sha256") or evidence.get("as_of") != date or answers.get("input_manifest_sha256") != manifest["sha256"]:
        raise ValueError("weekly strategy follow-up needs this week's frozen input_manifest_sha256")
    files = {item["path"]: item for item in manifest["files"] if item.get("status") == "captured"}
    records = {}
    cache = {}
    if any("pairs" in case or "no_opportunity" in case for name in ("batch_app","batch_paper")
           for case in (answers.get(name,{}).get("costs") or {}).values()):
        for path,file in files.items():
            if path.startswith("output/live/book_b_live_execution/plan_intents/") and path.endswith(".json"):
                cache[path]=json.loads(_frozen(file))
            if path=="output/live/paper_trades.jsonl":
                cache[path]=[json.loads(line) for line in _frozen(file).splitlines() if line]
    for name in ARMS:
        row = _review_row(answers, name, today)
        costs = row.get("costs") or {}
        if set(costs) != set(COSTS):
            raise ValueError(f"weekly strategy follow-up {name} needs normal and stress results or gaps")
        for cost, leg in costs.items():
            if _text(leg.get("gap")):
                if set(leg) != {"gap"}:
                    raise ValueError(f"weekly strategy follow-up {name}: missing evidence cannot supply a net result")
                continue
            if PROTOCOL not in files:
                raise ValueError("weekly strategy follow-up frozen dated protocol missing")
            if _text(leg.get("no_opportunity")):
                if name=="whole_order":
                    view=evidence.get("day_limit_pair") or {}
                    if view.get("status")!="observed" or view.get("current") is not True:
                        raise ValueError("strategy follow-up no new allocation requires the current authenticated DAY receipt chain")
                _no_opportunities(name, leg, files, cache, today)
            else:
                _audit_pairs(name, cost, leg, files, cache, date)
        records[name] = {k: row[k] for k in ("summary", "owner", "next_review", "costs")}
        records[name]["basis"] = "owner_calculation_from_frozen_inputs_not_verified_strategy_performance"
        records[name]["period"] = "cumulative_post_registration_closed_pairs; do_not_sum_across_weeks"

    prior, sources, through = _legacy_week(files, date)
    for name, (_, qty, _, _, original, digest) in LEGACY.items():
        row = _review_row(answers, name, today)
        if set(row) != {"summary", "owner", "next_review"}:
            raise ValueError(f"weekly strategy follow-up {name}: old-lot numbers are derived from frozen originals")
        file = files.get(original, {})
        origin_ok = file.get("sha256") == digest and PROTOCOL in files
        legs = prior["lots"][name] if prior and origin_ok else {}
        reason = None
        if not origin_ok:
            reason = "frozen registered Friday lot or protocol missing/checksum mismatch"
        elif not legs or (through < date and any(leg["remaining"] and not leg.get("first_gap") for leg in legs.values())):
            reason = "earliest outstanding close after " + (through or "2026-11-27") + " unverified"
        records[name] = {**row, "original_shares": qty, "original_path": original,
                         "original_sha256": file.get("sha256"), "through": through,
                         "costs": legs, "coverage_gap": reason}
    return {"input_manifest_sha256": manifest["sha256"], "protocol_sha256": files.get(PROTOCOL, {}).get("sha256"),
            "historical_close_sources": sources, "studies": records}


def render(state):
    if state is None:
        return []
    lines = ["", "## 仓位、整单与 11 月 27 日历史模拟仓位", ""]
    for name, row in state["studies"].items():
        lines.append(f"- {TITLES[name]}。{row['summary']} 负责人 {row['owner']}，下次复核 {row['next_review']}。")
        if row.get("coverage_gap"):
            lines.append(f"  - 取证缺口 {row['coverage_gap']}")
        for cost, leg in row["costs"].items():
            if name in LEGACY:
                net = sum(sale["net_cents"] for sale in leg["sales"])
                result = f"已结 {net / 100:+,.2f} 元" if leg["sales"] else "尚无已结交易"
                result += f"，剩余 {leg['remaining']} 股"
                if leg.get("first_gap"):
                    result += f"，首缺 {leg['first_gap']['day']} {leg['first_gap']['reason']}"
            else:
                result = leg.get("gap") or (f"本周无新分配或触发，共核 {len(leg['sessions'])} 个交易日。{leg['no_opportunity']}。既有持仓本周退出、费用与账户累计损益另核。" if "no_opportunity" in leg else "") or "登记日以来闭合配对累计：来源定位及算术已核，模拟价格、归因与队列待证。 " + "，".join(f"{arm} {value / 100:+,.2f} 元 ({leg['fee_basis'][arm]})"
                                                     for arm,value in leg["net_cents"].items())
            lines.append(f"  - {cost}：{result}")
    return lines
