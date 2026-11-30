"""Synthetic holdings mature on the following observed session; no broker or scheduled producer."""
import datetime as dt
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from xiaocao.research import entry_clock, relay_cycle, weekly_pilot_milestone as milestone
from xiaocao.research.weekly_evidence import observe_entry_cycle


def genuine_native_sources(day, fixed_day=None):
    """A producer-authored 40-date selected packet, including its actual formal research_run artifacts."""
    clock_report, producer = milestone._producer()
    fixed_day = fixed_day or day
    end = dt.date.fromisoformat(fixed_day)
    sessions = sorted((end - dt.timedelta(days=i)).isoformat() for i in range(65)
                      if (end - dt.timedelta(days=i)).weekday() < 5)[-41:]
    stamp = sessions[0] + "T09:17:00+08:00"
    clock = {"activated_at": stamp, "protocol": entry_clock.PROTOCOL, "accounts": entry_clock.new_accounts(), "days": {}}
    cycle = relay_cycle.initial(stamp)
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        book = root / milestone.PREFIX
        for i, date in enumerate(sessions):
            selected = i < 40
            plans = {name: {"orders": [{"code": "000001.XSHE"}] if selected else []} for name in clock["accounts"]}
            effects = {phase: {name: [] for name in plans} for phase in ("0931", "0946", "1500")}
            for name, account in clock["accounts"].items():
                arm, cost = name.split("/")
                if arm not in {"selected_0931", "selected_0946"}:
                    continue
                phase = arm[-4:]
                if selected:
                    effects[phase][name].append({"status": "model_buy", "code": "000001.XSHE", "shares": 100, "basis": 100000})
                    account["buys"] += 1
                if i:
                    pnl = (1300 + i if phase == "0946" else 500) + i - (20 if cost == "stress" else 0)
                    effects["1500"][name].append({"status": "model_sell", "code": "000001.XSHE", "entry_day": sessions[i-1],
                                                  "shares": 100, "pnl": pnl})
                    account["nav"] += pnl
                    account["cash"] = account["nav"]
            clock["days"][date] = {
                "freeze": {"observed_at": date+"T09:26:01+08:00", "universe": {"selected": selected}, "plans": plans},
                "phases": {phase: {"status": "observed", "effects": vals} for phase, vals in effects.items()},
                "closing_nav_cents": {name: a["nav"] for name, a in clock["accounts"].items()}}
        producer.publish_review(book, fixed_day, clock, clock_report(clock), cycle, publish=True)
        if day != fixed_day:
            clock["days"][day] = {"phases": {"1500": {"status":"observed", "effects":{}}},
                                  "closing_nav_cents": {name: a["nav"] for name, a in clock["accounts"].items()}}
            producer.publish_review(book, day, clock, clock_report(clock), cycle, publish=True)
        (book / "registration.json").write_bytes(producer.encode({"activated_at": stamp, "protocol": relay_cycle.PROTOCOL}))
        return {str(p.relative_to(root)): p.read_bytes() for p in root.glob("output/**/*.json*") if p.is_file()}


def test_observed_stress_guard_recomputed_from_forty_bound_opportunities():
    day = "2027-02-05"
    content = genuine_native_sources(day)
    observed = observe_entry_cycle(content, dt.date.fromisoformat(day))
    result = milestone.qualification(content, observed, "selected")
    assert result["opportunity_days"] == 40 and set(result["guard_manifests"]) == {"stress/selected_0931"}
    later = "2027-02-12"
    content = genuine_native_sources(later, day)
    obs = observe_entry_cycle(content, dt.date.fromisoformat(later))
    assert milestone.qualification(content, obs, "selected")["decision_date"] == day


def test_self_consistent_positive_label_cannot_replace_original_economics():
    day = "2027-02-05"
    content = genuine_native_sources(day)
    review = milestone.PREFIX + "reviews/" + day + ".json"
    fixed_path = milestone.PREFIX + "milestones/selected-40.json"
    report = json.loads(content[review])
    fixed = report["studies"]["selected"]["fixed_decision"]
    _, producer = milestone._producer()
    # Keep both original summary hashes consistent while replacing its sample with one observation.
    fixed["dates"] = fixed["dates"][:1]
    content[fixed_path] = producer.encode(fixed)
    content[review] = producer.encode(report)
    native = {"status":"observed", "through_review_date":True, "path":review, "sha256":milestone._sha(content[review])}
    with pytest.raises(ValueError, match="fixed sample date"):
        milestone.qualification(content, native, "selected")


def test_claiming_a_different_positive_control_or_guard_protocol_is_rejected():
    day = "2027-02-05"
    content = genuine_native_sources(day)
    review = milestone.PREFIX+"reviews/"+day+".json"
    report = json.loads(content[review])
    fixed = report["studies"]["selected"]["fixed_decision"]
    ref = fixed["manifests"]["stress/selected_0931"]
    path = "output/research/runs/" + Path(ref["path"]).parent.name + "/manifest.json"
    manifest = json.loads(content[path])
    manifest["parameters"]["n_tried"] = 1
    _, producer = milestone._producer()
    content[path] = producer.encode(manifest)
    ref["sha256"] = milestone._sha(content[path])
    content[milestone.PREFIX+"milestones/selected-40.json"] = producer.encode(fixed)
    content[review] = producer.encode(report)
    observed = observe_entry_cycle(content, dt.date.fromisoformat(day))
    with pytest.raises(ValueError, match="original protocol"):
        milestone.qualification(content, observed, "selected")
