"""Read-only qualification of a natural entry/relay study's fixed APP-research referral."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

from xiaocao.research import guards
from xiaocao.research.entry_clock import COSTS, PROTOCOL as CLOCK_PROTOCOL
from xiaocao.research.relay_cycle import PROTOCOL as RELAY_PROTOCOL, review as relay_review

PREFIX = "output/research/entry_clock_forward/"


def _check(test, message):
    if not test:
        raise ValueError(message)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _producer():
    # Scheduled CLI loads sibling scripts directly. Library callers can be outside
    # that checkout; resolve the same pure calculations from its packaged scripts.
    scripts = str(Path(__file__).resolve().parents[3] / "scripts")
    sys.path.insert(0, scripts)
    try:
        import research_entry_clock as clock
        import research_forward_review as forward
        return clock.report, forward
    finally:
        sys.path.remove(scripts)


def _account(contents, record, name, activation):
    digest = record["source_hashes"][name]
    raw = contents[PREFIX + "evidence/" + digest + ".json"]
    _check(_sha(raw) == digest, "funded account hash mismatch")
    state = json.loads(raw)
    protocol = CLOCK_PROTOCOL if name == "clock" else RELAY_PROTOCOL
    _check(state["protocol"] == protocol, "unregistered funded account protocol")
    start = dt.datetime.fromisoformat(state["activated_at"])
    _check(start.utcoffset() == dt.timedelta(hours=8) and (name == "clock" or start.isoformat() == activation),
           "invalid account activation")
    _check(all(start.date() <= dt.date.fromisoformat(d) <= dt.date.fromisoformat(record["as_of"])
               for d in state["days"]), "funded account outside its registered observation dates")
    return state


def _economics(contents, source, activation, study, clock_report, producer):
    clock = _account(contents, source, "clock", activation)
    cycle = _account(contents, source, "cycle", activation)
    lots, unbound = producer.clock_lots(clock)
    arm, controls = producer.STUDIES[study]
    old = clock_report(clock)
    cr = relay_review(cycle)
    relay = study == "relay"
    if relay:
        dates = cr["mature_dates"]
        _check(cr["episodes"] >= 3 and not cr["funded_gaps"] and len(cr["gaps"]) <= .10 * len(cycle["days"]),
               "relay rotation episodes or funded source coverage insufficient")
    else:
        dates = old["mature_opportunity_days"][study]["dates"]
        relevant = {f"{a}/{cost}" for a in (arm, *controls) for cost in COSTS}
        _check(not relevant.intersection(unbound | set(old["first_unpriced_path_event"])),
               "unbound or unpriced clock account")
    _check(len(dates) >= 40 and sorted(set(dates)) == dates, "fewer than 40 distinct mature original opportunities")
    rows = producer.observations(study, dates, lots, cycle)
    evidence = producer.settlement_evidence(study, rows, lots, cycle, old, cr)
    for label, values in rows.items():
        gap, settlements = evidence[label]
        _check(all(settlements[d] is not None and d <= settlements[d] <= source["as_of"]
                   and (gap is None or settlements[d] < gap) for d in dates),
               "unsettled or conditional funded comparison: " + label)
    control = "rank" if relay else controls[0]
    state = cycle if relay else clock
    risk = producer.drawdown(state, arm + "/stress", relay)
    limit = 2.0 if study == "cold" else producer.drawdown(state, control + "/stress", relay)
    _check(risk <= limit, "current funded stress drawdown exceeds registered control")
    return rows, dates, risk, limit


def _guard(contents, producer, ref, study, name, rows):
    stem = "forward-" + study + "-" + name.replace("/", "-") + "-" + _sha(producer.encode(rows))[:16]
    folder = "output/research/runs/" + stem + "/"
    original_path = Path(ref["path"])
    _check(original_path.name == "manifest.json" and original_path.parent.name == stem,
           "formal run was not generated for these funded rows")
    raw = contents[folder + "manifest.json"]
    manifest = json.loads(raw)
    trade_bytes = contents[folder + "trades.jsonl"]
    verdict = json.loads(contents[folder + "verdict.json"])
    parameters = {"n_tried": RELAY_PROTOCOL["n_tried"], "min_days": 8, "cache_only": True, "alpha": .05}
    protocol = RELAY_PROTOCOL["id"] if study == "relay" else CLOCK_PROTOCOL["version"]
    _check(manifest["schema_version"] == 1 and manifest["protocol_id"] == protocol
           and manifest["run_id"] == manifest["hypothesis_id"] == stem and manifest["parameters"] == parameters
           and ref["sha256"] == _sha(raw) and manifest["inputs"]["n_rows"] == 40
           and manifest["inputs"]["trades_sha256"] == _sha(trade_bytes)
           and manifest["inputs"]["contains_retrospective_selection"] is False
           and trade_bytes == b"".join(producer.encode(r) + b"\n" for r in rows),
           "research_run original protocol, controls, inputs or row identity differ")
    recomputed = guards.evaluate_hypothesis(rows, **parameters)
    _check(manifest["verdict"]["status"] == ref["status"] == verdict["verdict"] == recomputed["verdict"] == "PASS"
           and all(verdict.get(k) == v for k, v in recomputed.items()),
           "fixed formal verdict differs from original funded rows")
    return {"path": folder + "manifest.json", "sha256": ref["sha256"]}


def qualification(contents, native_observation, study_name):
    """Validate both fixed economics and current risk; this allows referral only."""
    try:
        clock_report, producer = _producer()
        _check(study_name in producer.STUDIES and native_observation["status"] == "observed"
               and native_observation["through_review_date"], "current registered study observation required")
        path = native_observation["path"]
        raw = contents[path]
        current = json.loads(raw)
        _check(path == PREFIX + "reviews/" + current["as_of"] + ".json" and _sha(raw) == native_observation["sha256"]
               and current["status"] == "observed" and current["authority"] == 0
               and current["owner"] == "xiaocao-weekly-deep-review", "current review source mismatch")
        rec = current["studies"][study_name]
        _check(rec["stage"] == "app_pilot_review_due" and rec["current_blockers"] == [], "current risk hold")
        milestone = contents[PREFIX + "milestones/" + study_name + "-40.json"]
        fixed = rec["fixed_decision"]
        _check(producer.encode(fixed) == milestone and fixed["study"] == study_name
               and fixed["decision"] == "app_pilot_review_due" and fixed["blockers"] == []
               and fixed["as_of"] <= current["as_of"], "fixed positive milestone missing or superseded")
        reg = json.loads(contents[PREFIX + "registration.json"])
        _check(reg["protocol"] == RELAY_PROTOCOL, "original registration protocol mismatch")
        args = reg["activated_at"], study_name, clock_report, producer
        rows, dates, _, limit = _economics(contents, fixed, *args)
        _check(fixed["dates"] == dates[:40] and fixed["stress_drawdown_limit_pct"] == limit,
               "fixed sample date or registered drawdown limit mismatch")
        keys = (*producer.ECONOMIC_CHECKS, "opportunity_days", "funded_days", "contrast_days")
        _check(set(rows) == set(fixed["comparisons"]), "missing required cost or control")
        expected_runs = {key for key in rows if key.startswith("stress/")}
        _check(set(fixed["manifests"]) == expected_runs, "missing registered stress control")
        verified = {}
        for label, all_rows in rows.items():
            cohort = all_rows[:40]
            diag = producer.diagnostics(cohort, dates[:40])
            _check(all(fixed["comparisons"][label][k] == diag[k] for k in keys)
                   and diag["contrast_days"] >= 8 and all(diag[k] > 0 for k in producer.ECONOMIC_CHECKS),
                   "insufficient original fixed funded economics: " + label)
            if label in expected_runs:
                verified[label] = _guard(contents, producer, fixed["manifests"][label], study_name, label, cohort)

        later, current_dates, risk, _ = _economics(contents, current, *args)
        _check(risk <= limit and rec["matured"] == len(current_dates), "current drawdown or denominator disagrees")
        original_dates = set(fixed["dates"])
        for label, compared in later.items():
            _check([r for r in compared if r["day"] in original_dates] == rows[label][:40],
                   "current account no longer reproduces the original fixed funded cohort")
        additional = set(current_dates) - original_dates
        if len(additional) >= 20:
            for label, values in later.items():
                recent = [r for r in values if r["day"] in additional][-20:]
                _check(sum(r["strat_cents"] for r in recent) > 0
                       and sum(r["strat_cents"] - r["base_cents"] for r in recent) > 0,
                       "recent settled economics failed: " + label)
        return {"study": study_name, "source": path, "source_sha256": _sha(raw), "milestone_sha256": _sha(milestone),
                "decision_date": fixed["as_of"], "opportunity_days": 40, "guard_manifests": verified}
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, ImportError, IndexError) as exc:
        raise ValueError(f"native funded pilot referral evidence gap: {exc}") from exc
