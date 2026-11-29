import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_app_hold_exit as h

pytestmark = pytest.mark.app_simulation
DAY = "2026-11-30"
NEXT = "2026-12-01"
CODE = "300001.XSHE"


def case(lot="lot-a"):
    return {
        "id": lot,
        "lot": lot,
        "code": CODE,
        "date": DAY,
        "family": "natural",
        "group": "large_daily_gain",
        "shares": 1800,
        "bid": 17.27,
        "down": 12.43,
        "bid_shares": 1000,
        "quoted_at": h.at(DAY, "1445").isoformat(),
    }


def base(book, cases):
    root = book / "hold_exit"
    legacy = h.put(
        root / "closing" / (h.LEGACY_DAY + ".json"),
        {"day": h.LEGACY_DAY, "cases": [], "gaps": []},
    )
    h.put(
        root / "registration.json",
        {"protocol": h.PROTOCOL, "legacy_sha256": legacy["digest"]},
    )
    h.put(root / "closing" / (DAY + ".json"), {"day": DAY, "cases": cases, "gaps": []})
    for day, ds in [(DAY, [DAY]), (NEXT, [DAY, NEXT])]:
        h.put(root / "calendar" / (day + ".json"), {"day": day, "sessions": ds})
    return root


def bid(book, slot, price, depth):
    raw = {"code": CODE, "buyPrice1": price, "buyVol1": depth}
    q = {
        "code": CODE,
        "bid": price,
        "down": 12.43,
        "bid_shares": depth,
        "quoted_at": h.at(NEXT, slot).isoformat(),
        "source": raw,
        "source_sha256": h.digest(h.encode(raw)),
    }
    h.put(
        book / "quotes" / NEXT / (slot + ".json"),
        {"day": NEXT, "slot": slot, "quotes": {CODE: q}, "errors": {}},
    )


def test_same_quantity_partial_closing_and_equal_capital_multi_ticket_cost(tmp_path):
    root = base(tmp_path, [case()])
    left = h.status(tmp_path, DAY)["cases"][0]
    assert left["close"]["remaining"] == 800 and left["carry"]["remaining"] == 1800
    assert left["close"]["tickets"][0]["normal"]["net_cents"] == 1725601
    assert left["delta_yuan"]["normal"] is None
    bid(root, "0930", 17.50, 1000)
    bid(root, "0945", 17.10, 800)
    done = h.status(tmp_path, NEXT)["cases"][0]
    assert done["complete"] and not done["coverage_gap"]
    assert [t["normal"]["shares"] for t in done["close"]["tickets"]] == [1000, 800]
    assert [t["normal"]["shares"] for t in done["carry"]["tickets"]] == [1000, 800]
    # Both paths pay a separate commission for each actual modeled partial ticket.
    assert done["delta_yuan"]["normal"] == -90.03


def test_two_lots_share_one_bid_and_missing_window_stays_unpriced(tmp_path):
    root = base(tmp_path, [case(), case("lot-b")])
    cases = h.status(tmp_path, DAY)["cases"]
    assert [r["close"]["remaining"] for r in cases] == [800, 1800]
    bid(root, "0945", 17.10, 3600)
    result = h.status(tmp_path, NEXT)
    assert result["families"]["natural"]["matched"] == 0
    assert result["families"]["natural"]["completed"] == 2
    assert all(
        c["coverage_gap"] and c["delta_yuan"]["normal"] is None for c in result["cases"]
    )


def test_opening_quote_rejects_wrong_or_stale_instrument_and_accepts_bound_zero_bid():
    mark = h.at(NEXT, "0930") + timedelta(seconds=3)

    class Provider:
        def second_line_detail_info(self, code):
            return {
                code: {
                    "code": code,
                    "tradeDate": "20261201",
                    "tradeTimestamp": self.source_time,
                    "tradeStatus": "T",
                    "upPrice": 19,
                    "downPrice": 12,
                    "buyPrice1": 0,
                    "buyVol1": 0,
                }
            }

    provider = Provider()
    provider.source_time = "09:29:59"
    with pytest.raises(ValueError, match="stale"):
        h.quote_at(provider, CODE, NEXT, "0930", lambda: mark)
    provider.source_time = "09:30:01"
    assert h.quote_at(provider, CODE, NEXT, "0930", lambda: mark)["bid_shares"] == 0


def test_gain_evidence_with_unknown_price_band_keeps_a_separate_denominator():
    assert h.band("LARGE_DAILY_GAIN", 17.26, None) == "large_gain_upper_unverified"
    assert h.band("LARGE_DAILY_GAIN", 17.26, 18.65) == "large_daily_gain"
    assert h.band("NEAR_LIMIT_UP", 18.64, 18.65) == "near_upper_limit"
    with pytest.raises(ValueError, match="inconsistent"):
        h.band("NEAR_LIMIT_UP", 17.26, 18.65)


@pytest.mark.parametrize(("status", "sold_code", "expected"),
                         [("executed", "600001.XSHG", 1), ("pending", "600001.XSHG", 1),
                          ("executed", CODE, 0), ("pending", CODE, 0)])
def test_mixed_original_closing_batch_accounts_for_same_code_depth(tmp_path, status, sold_code, expected):
    state = tmp_path / "book_b_live_execution"
    runs = state / "runs/intraday"
    (runs / "archive").mkdir(parents=True)
    (state / "plan_intents").mkdir()
    stamp = h.at(DAY, "1445").isoformat()
    lots = [{"owned_lot_id": key, "code": code, "entry_date": h.LEGACY_DAY,
             "shares": 1800, "sellable_shares": 1800} for key, code in (("held", CODE), ("sold", sold_code))]
    rows = []
    for lot in lots:
        sale = lot["owned_lot_id"] == "sold"
        row = {**lot, "trade_date": DAY, "logical_account_id": "primary", "broker_snapshot_sha256": "a" * 64,
               "book": "B", "environment": "live", "phase": "closing", "decision_phase": "eod_discipline",
               "latest_price": 17.26, "market_guard_up_price": 18.65, "market_guard_down_price": 12.43,
               "market_pct_change": 11.07, "market_guard_observed_at": stamp, "recorded_at": stamp,
               "market_guard_status": "T", "best_bid_price": 17.27, "best_bid_volume": 1000,
               "sell_authorized": sale, "triggered": sale, "sell_reason": "DRAWDOWN" if sale else None,
               "strong_hold_reason": None if sale else "LARGE_DAILY_GAIN",
               "previous_hash": rows[-1]["event_hash"] if rows else None}
        rows.append({**row, "event_hash": h.digest(h.encode(row))})
    (state / "book_b_live_decisions.jsonl").write_bytes(b"\n".join(map(h.encode, rows)))
    plan = {"plan_id": "original-sale", "owned_lot_id": "sold", "code": sold_code,
            "trade_date": DAY, "book": "B", "environment": "live", "logical_account_id": "primary", "side": "SELL"}
    receipt = {"plan_id": plan["plan_id"], "plan_hash": h.digest(h.encode(plan))}
    (state / "plan_intents/sold.json").write_bytes(h.encode({**receipt, "plan": plan}))
    account = {"trade_date": DAY, "logical_account_id": "primary", "broker_snapshot_observed_at": stamp,
               "broker_snapshot_sha256": "a" * 64, "lots": lots}
    run_id = DAY + "-closing-mixed"
    def original(**updates):
        raw = h.encode({"trade_date": DAY, "phase": "closing", "run_id": run_id, "status": status,
                        "route": "native-app", "execute_sells_requested": True, "account": account,
                        "execution_receipts": [receipt], "decisions": rows, **updates})
        (runs / (DAY + "-closing.json")).write_bytes(raw)
        (runs / "archive" / (run_id + ".json")).write_bytes(raw)
    original()
    observed = h.closing(tmp_path, DAY)
    assert [c["lot"] for c in observed["cases"]] == ["held"] * expected
    assert [g["lot"] for g in observed["gaps"]] == ["held"] * (1 - expected)
    original(status="observed", execution_receipts=[], reconciliation_receipts=[{**receipt, "state": "pending"}])
    assert [c["lot"] for c in h.closing(tmp_path, DAY)["cases"]] == ["held"] * expected
    original(execution_receipts=[{**receipt, "plan_hash": "0" * 64}])
    with pytest.raises(ValueError, match="lot identity"):
        h.closing(tmp_path, DAY)
    original(decisions=rows[:1])
    with pytest.raises(ValueError, match="incomplete closing decisions"):
        h.closing(tmp_path, DAY)


def test_no_repurchase_after_a_fully_sold_pair(tmp_path):
    root = base(tmp_path, [case()])
    bid(root, "0930", 17.5, 2000)
    repeated = {**case(), "id": "another-decision", "date": NEXT}
    h.put(root / "closing" / (NEXT + ".json"), {"day": NEXT, "cases": [repeated], "gaps": []})
    observed = h.status(tmp_path, NEXT)
    assert observed["families"]["natural"]["unique_lots"] == observed["families"]["natural"]["matched"] == 1
    assert observed["excluded_overlaps"][0]["id"] == "another-decision"
