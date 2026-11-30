"""Durable, research-only Friday investment decisions from frozen inputs."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

import yaml

from xiaocao.research import guards
from xiaocao.research.eod_feedback import WEEKLY_LEDGER

START = "2026-12-04"
SEED_PROTOCOL = "docs/research/2026-11-30-mode-cash.json"
REGISTRY = "reference/experience/research_protocols.yaml"
SEED = "mode-cash"
SEED_THESIS = "仅把买前同模式可成交绝对收益非正的原单留现金，能在保留弱市赢家的同时改善扣费后收益。"
ACTIONS = {"continue_paper", "repair_evidence", "retire", "refer_app_review", "monitor_app_pilot", "hold_app_pilot", "propose_protocol_review"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")


def _require(ok, message):
    if not ok:
        raise ValueError("weekly strategy insights: " + message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _day(text):
    _require(isinstance(text, str) and dt.date.fromisoformat(text).isoformat() == text, "invalid ISO date")
    return text


def _number(x):
    return type(x) in (float, int) and math.isfinite(x)


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inventory(contents: dict[str, bytes], day: str) -> dict:
    """Keep every previously reviewed ID, including closures, across legacy/no-report weeks."""
    if not isinstance(day, str):
        day = day.isoformat()
    _day(day)
    states = {SEED: {"thesis": SEED_THESIS, "first_seen": "2026-11-30"}}
    gaps = []
    seed_raw = contents.get(SEED_PROTOCOL)
    if seed_raw is not None:
        try:
            declaration = json.loads(seed_raw)
            stamp = dt.datetime.fromisoformat(declaration["registered_at"])
            _require(stamp.utcoffset() == dt.timedelta(hours=8) and stamp.date().isoformat() == "2026-11-30"
                     and declaration["insight_id"] == SEED, "invalid dated mode-cash registration")
            trial = {k:declaration[k] for k in ("protocol_id","hypothesis_id","oos_split","decision_date","max_drawdown_pct",
                                                   "n_tried","alpha","min_days")}
            _require(trial["protocol_id"] == "shortline-book-b-v1" and trial["hypothesis_id"] == "mode-cash-forward"
                     and "2026-11-30" < _day(trial["oos_split"]) <= _day(trial["decision_date"])
                     and _number(trial["max_drawdown_pct"]) and 0 < trial["max_drawdown_pct"] <= 100,
                     "invalid mode cash trial")
            states[SEED].update(trial=trial, trial_registered_at="2026-11-30", registration_sha256=_digest(seed_raw))
        except (ValueError, KeyError, TypeError):
            gaps.append("invalid_seed_registration")
    by_date = {}
    raw = contents.get(WEEKLY_LEDGER)
    if raw is None:
        gaps.append("prior_ledger_missing")
    else:
        for line, original in enumerate(raw.splitlines(), 1):
            if not original.strip():
                continue
            try:
                row = json.loads(original)
                when = _day(row["date"])
                if when < START or when >= day:
                    continue
                state = row.get("strategy_insights")
                if state is None:
                    gaps.append(f"missing_prior_decisions:{when}")
                    continue
                _require(state["as_of"] == when and state["authority"] == 0 and isinstance(state["items"], dict),
                         "invalid prior decision envelope")
                for key, item in state["items"].items():
                    _require(ID.fullmatch(key) and _text(item["thesis"]) and item["disposition"] in ACTIONS,
                             "invalid prior decision")
                if when in by_date:
                    _require(by_date[when] == state["items"], "conflicting prior decisions")
                by_date[when] = state["items"]
            except (ValueError, KeyError, TypeError, AttributeError):
                gaps.append(f"unreadable_prior_ledger_line:{line}")
    for when, reviews in sorted(by_date.items()):
        for key, item in reviews.items():
            old = states.get(key, {})
            if (old.get("disposition") == "retire" or (old and old.get("thesis") != item["thesis"])):
                gaps.append(f"conflicting_prior_identity:{when}:{key}")
                continue
            if key == SEED and old.get("registration_sha256") and item.get("registration_sha256") != old["registration_sha256"]:
                gaps.append(f"conflicting_prior_registration:{when}:{key}")
            states[key] = item
    # These trials were already registered by their own research owner and carry
    # a frozen fixed milestone. A newly due study does not need a second trial.
    from xiaocao.research.weekly_evidence import observe_entry_cycle
    native = observe_entry_cycle(contents, dt.date.fromisoformat(day))
    due, native_gaps = {}, {}
    report_path = native.get("path")
    try:
        raw_report = json.loads(contents[report_path]) if report_path else {}
    except (ValueError, KeyError, TypeError):
        raw_report = {}
    raw_studies = raw_report.get("studies", {}) if isinstance(raw_report, dict) else {}
    for name in ("selected", "cold", "relay"):
        key = "entry-cycle-" + name
        raw_study = raw_studies.get(name) if isinstance(raw_studies, dict) else None
        claims_ready = isinstance(raw_study, dict) and raw_study.get("stage") in {"app_pilot_review_due", "pause_pilot_review"}
        if not claims_ready and key not in states:
            continue
        verified = native.get("studies", {}).get(name, {})
        if claims_ready and key not in states:
            states[key] = {"first_seen": day, "thesis": f"按已登记 {name} 研究检验独立资金对照的可执行优势。"}
        if verified.get("weekly_action") == "app_pilot_review_due" and native.get("through_review_date"):
            # The archive reader binds the original bytes; the study-specific
            # verifier repeats the registered economics and guards on them.
            from xiaocao.research.weekly_pilot_milestone import qualification
            try:
                receipt = qualification(contents, native, name)
                original = states[key].get("native_milestone_sha256")
                _require(not original or original == receipt["milestone_sha256"], "original decision milestone changed")
                due[key] = receipt
                continue
            except ValueError as exc:
                reason = str(exc)
        else:
            reason = (native.get("reason") or verified.get("weekly_action") or "missing_current_registered_study")
        native_gaps[key] = {"study": name, "reason": reason, "source": report_path}
    return {"as_of": day, "native_due": due, "native_gaps": native_gaps, "open": {k: v for k,v in states.items() if v.get("disposition") != "retire"},
            "retired": sorted(k for k,v in states.items() if v.get("disposition") == "retire"),
            "gaps": gaps, "prior_ledger_sha256": _digest(raw) if raw is not None else None}


class _Frozen(Mapping):
    """Read only cited manifest members; normal weekly archives can exceed 100 MB."""
    def __init__(self, manifest):
        self.files = {r["path"]: r for r in manifest["files"] if r.get("snapshot_path")}
        self.cache = {}

    def read(self, path, *, valid=True):
        entry = self.files.get(path)
        _require(entry and (not valid or entry.get("status") == "captured"), f"missing frozen evidence {path}")
        if path not in self.cache:
            raw = Path(entry["snapshot_path"]).read_bytes()
            _require(_digest(raw) == entry["sha256"], f"frozen bytes changed {path}")
            self.cache[path] = raw
        return self.cache[path]

    def __iter__(self):
        return iter(self.files)

    def __len__(self):
        return len(self.files)

    def __getitem__(self, key):
        if key not in self.files:
            raise KeyError(key)
        return self.read(key, valid=False)

    def obj(self, path):
        return json.loads(self.read(path))

    def refs(self, rows, day, *, current=False):
        fresh = False
        since = (dt.date.fromisoformat(day) - dt.timedelta(days=6)).isoformat()
        _require(isinstance(rows, list) and rows, "cite frozen evidence with path, sha256 and locator")
        for ref in rows:
            path = ref["path"]
            if path == "@weekly/mode_cash_review":
                report = self.report
                _require(ref.get("sha256") == self.manifest_sha and report.get("as_of") == day
                         and ref.get("locator") in ("$", "/status", "/coverage", "/reasons")
                         and report.get("status") in {"observed","evidence_gap","zero_opportunity"},
                         "invalid current funded-workpaper reference")
                fresh = True
                continue
            raw = self.read(path)
            _require(ref.get("sha256") == self.files[path]["sha256"], "citation hash mismatch")
            locator = ref.get("locator")
            _require(_text(locator), "missing locator")
            ancestors = []
            if locator.startswith("line:"):
                _require(path.endswith(".jsonl"), "line:N is only valid for a JSONL observation")
                i = int(locator[5:])
                lines = raw.splitlines()
                _require(0 < i <= len(lines), "citation line outside artifact")
                selected = json.loads(lines[i-1])
            else:
                _require(path.endswith(".json") and (locator == "$" or locator.startswith("/")),
                         "use a JSON pointer, $ for a JSON document, or line:N")
                selected = json.loads(raw)
                if locator != "$":
                    for name in locator[1:].split("/"):
                        ancestors.append(selected)
                        if re.fullmatch(r"\d{4}-\d\d-\d\d", name):
                            ancestors.append({"day":name})
                        name = name.replace("~1", "/").replace("~0", "~")
                        if isinstance(selected, list):
                            _require(name.isdigit(), "invalid array index")
                            selected = selected[int(name)]
                        else:
                            selected = selected[name]
            nearest = None
            for obj in [*ancestors, selected]:
                if not isinstance(obj, dict):
                    continue
                dates = [str(obj[k])[:10] for k in ("trade_date","date","day","as_of","observed_at","created_at")
                         if isinstance(obj.get(k), str) and re.match(r"^\d{4}-\d\d-\d\d", obj[k])]
                _require(all(_day(d) <= day for d in dates), "future evidence")
                if dates:
                    nearest = dates[0]
            fresh |= nearest is not None and since <= nearest <= day
        _require(not current or fresh, "cite at least one current-week observation or manifest-bound coverage gap")
        return rows


def _registered(frozen, trial):
    registry = yaml.safe_load(frozen.read(REGISTRY))
    matches = [p for p in registry["protocols"] if p["id"] == trial["protocol_id"]]
    _require(len(matches) == 1 and matches[0].get("sample_policy", {}).get("guard") == "research_run.py",
             "registered applicable per-trade research_run protocol required")
    return matches[0]


def _field(obj, dotted):
    for key in dotted.split("."):
        obj = obj[key]
    return obj


def guard_rows(report, registration, cost):
    """Pair each closed original ticket on its own costed buy budget, with equal weight across trades."""
    _require(report["status"] == "observed", "complete funded mode-cash comparison required")
    original = report["costs"][cost]["original"]
    post = report["post_registration"]
    _require(post["registered_day"] == registration, "funded comparison registration mismatch")
    variant = post["costs"][cost]["mode_cash"]
    rows = []
    for lot, item in sorted(report["lots"].items()):
        if (registration < item["date"] <= report["as_of"] and item.get("exit_date")
                and item["date"] < item["exit_date"] <= report["as_of"] and lot not in original["open_shares"]
                and lot not in variant["open_shares"]):
            capital = item["original_ticket_cost_cents"][cost]
            _require(type(capital) is int and capital > 0, "invalid original costed ticket")
            rows.append({"lot_id": lot, "day": item["date"], "cost_case": cost, "selection_timing":"pre_entry",
                         "base_ret": original["lot_contribution_cents"][lot]/capital,
                         "strat_ret": variant["lot_contribution_cents"][lot]/capital})
    return rows


def _guard(frozen, trial, cost, registration, day, protocol, path, report):
    _require(path == f"output/research/runs/mode-cash-forward-{trial['decision_date']}/{cost}/manifest.json",
             "invalid registered run path")
    folder = PurePosixPath(path).parent
    run = frozen.obj(path)
    _require(run["protocol_id"] == trial["protocol_id"] and run["hypothesis_id"] == trial["hypothesis_id"]
             and registration < _day(run["created_at"][:10]) <= day, "run identity/date mismatch")
    _require(all(_field(run,k) is not None for k in protocol["required_manifest_fields"]),
             "incomplete protocol manifest")
    for artifact in protocol["required_artifacts"]:
        _require(PurePosixPath(artifact).name == artifact, "unsupported registered artifact")
        frozen.read(str(folder / artifact))
    verdict = frozen.obj(str(folder / "verdict.json"))
    raw = frozen.read(str(folder / "trades.jsonl"))
    trades = [json.loads(line) for line in raw.splitlines() if line.strip()]
    _require(run["verdict"]["status"] == verdict.get("verdict") == "PASS"
             and run["inputs"]["trades_sha256"] == _digest(raw) and run["inputs"]["n_rows"] == len(trades)
             and run["inputs"].get("contains_retrospective_selection") is not True, "frozen PASS and trade checksum required")
    expected = {row["lot_id"]: row for row in guard_rows(report, registration, cost)}
    _require(expected and len(trades) == len(expected) and {t.get("lot_id") for t in trades} == set(expected),
             "guard rows must cover the same original closed cohort")
    for row in trades:
        fact = expected[row["lot_id"]]
        _require(all(row.get(k) == fact[k] for k in ("day","selection_timing","cost_case"))
                 and all(_number(row.get(k)) and abs(row[k] - fact[k]) * report["lots"][row["lot_id"]]["original_ticket_cost_cents"][cost] < .001
                         for k in ("base_ret","strat_ret")), "guard economics disagree with original funded lot")
    _require(min(t["day"] for t in trades) < trial["oos_split"] <= max(t["day"] for t in trades),
             "both prospective periods required")
    pars = run["parameters"]
    _require(all(pars.get(k) == trial[k] for k in ("alpha","min_days","n_tried") if k in trial)
             and pars["cache_only"] is True and type(pars["min_days"]) is int and pars["min_days"] > 0
             and _number(pars["alpha"]) and 0 < pars["alpha"] <= .05 and type(pars["n_tried"]) is int
             and pars["n_tried"] > 0, "invalid research guard parameters")
    rerun = guards.evaluate_hypothesis(trades, **{k: pars[k] for k in ("alpha","min_days","n_tried","cache_only")})
    _require(rerun["verdict"] == "PASS", "recomputed trade guard did not pass")
    return _digest(raw)


def _qualification(frozen, old, day, evidence):
    """Determine a research referral from previous registration and two funded/OOS comparisons."""
    trial = old["trial"]
    registered = old["trial_registered_at"]
    _require(day >= trial["decision_date"], "registered decision date has not arrived")
    protocol = _registered(frozen, trial)
    report = evidence["mode_cash_review"]
    _require(report["status"] == "observed" and report["as_of"] == day, "current observed mode-cash accounts required")
    paths = {}
    split = trial["oos_split"]
    first_windows, later_windows = set(), set()
    for lot in report["lots"].values():
        if lot["decision"] == "cash" and lot.get("exit_date"):
            window = (lot["mode"], lot["mode_state_window"], lot["mode_evidence_latest_date"])
            if registered < lot["date"] <= lot["exit_date"] < split:
                first_windows.add(window)
            elif split <= lot["date"] <= lot["exit_date"] <= day:
                later_windows.add(window)
    _require(first_windows - later_windows and later_windows - first_windows, "independent mode windows required in both periods")
    pair_root = f"output/research/runs/mode-cash-forward-{trial['decision_date']}/"
    _require(old.get("registration_sha256") == frozen.files[SEED_PROTOCOL]["sha256"], "missing original registration")
    from xiaocao.research.mode_cash_guard_runs import registration_digest, source_digest
    declaration = frozen.obj(SEED_PROTOCOL)
    immutable_pair = frozen.obj(pair_root+"pair.json")
    expected = {f"{c}/{suffix}" for c in ("normal","stress") for suffix in ("manifest.json","trades.jsonl","verdict.json")}
    rows = {c: guard_rows(report, registered, c) for c in ("normal","stress")}
    _require(immutable_pair["schema_version"] == 1 and immutable_pair["decision_date"] == day
             and immutable_pair["registered_day"] == registered and immutable_pair["registration_sha256"] == registration_digest(declaration)
             and set(immutable_pair["files"]) == expected and immutable_pair["source_sha256"] == source_digest(declaration,report,rows)
             and all(_digest(frozen.read(pair_root+file)) == immutable_pair["files"][file] for file in expected),
             "formal cost pair does not match its original dated registration or funded inputs")
    for cost in ("normal", "stress"):
        base = report["costs"][cost]["original"]
        candidate = report["post_registration"]["costs"][cost]["mode_cash"]
        schedule = sorted(base["nav_cents"])
        first = max(d for d in schedule if d <= registered)
        mid = max(d for d in schedule if registered < d < split)
        end = max(schedule)
        _require(split <= end <= day and end >= trial["decision_date"], "mature forward periods missing")
        for a,b in ((first,mid),(mid,end)):
            original_ret = base["nav_cents"][b] / base["nav_cents"][a] - 1
            candidate_ret = candidate["nav_cents"][b] / candidate["nav_cents"][a] - 1
            _require(candidate_ret > max(original_ret, 0), "independent funded period not supportive")
        path = pair_root+cost+"/manifest.json"
        _guard(frozen, trial, cost, registered, day, protocol, path, report)
        paths[cost] = frozen.files[path]["sha256"]
    _require(paths["normal"] != paths["stress"], "cost runs must differ")
    return {"protocol_id": trial["protocol_id"], "mode_cash_input_manifest_sha256": evidence["input_manifest"]["sha256"],
            "manifests": paths}


def _handoff(item, day):
    hand = item["handoff"]
    for field in ("app_owner", "stop", "rollback", "paired_shadow", "authority_basis"):
        _require(_text(hand.get(field)), f"handoff missing {field}")
    _require(_number(hand["budget_yuan"]) and hand["budget_yuan"] > 0 and type(hand["max_assignments"]) is int
             and hand["max_assignments"] > 0 and _day(hand["end_date"]) > day, "bounded new pilot handoff required")
    return hand


def _check_pilot_window(frozen, key, hand, day):
    folder = f"output/live/book_b_live_execution/strategy_pilots/{key}/"
    _require(day <= hand["end_date"] and folder + "pause" not in frozen, "pilot term or pause requires hold or retire")
    limit = hand["max_assignments"]
    paths = [p for p in frozen if p.startswith(folder+"assignments/") and p.endswith(".json")]
    if folder+"authorization.json" in frozen or paths:
        auth = frozen.obj(folder+"authorization.json")
        scope = auth["scope"]
        _require(scope["experiment"] == key and scope["environment"] == "app_server_simulation"
                 and type(scope["maximum_assignments"]) is int and 0 < scope["maximum_assignments"] <= limit
                 and _number(scope["maximum_yuan"]) and 0 < scope["maximum_yuan"] <= hand["budget_yuan"],
                 "incompatible APP authorization; hold or retire")
        limit = scope["maximum_assignments"]
    _require(len(paths) < limit, "pilot assignment ceiling reached: hold or retire")
    return folder


def _pilot_observation(frozen, item, key, hand, day, referral_day):
    """An APP experiment's own authorization and assignment prove observation, never a fill."""
    refs = frozen.refs(item["pilot_refs"], day)
    _require(len(refs) == 2, "cite APP pilot authorization and original assignment")
    auth_path, assignment_path = (r["path"] for r in refs)
    folder = _check_pilot_window(frozen, key, hand, day)
    _require(auth_path == folder + "authorization.json" and assignment_path.startswith(folder + "assignments/"),
             "use this strategy pilot's owned authorization and assignment")
    auth, assigned = frozen.obj(auth_path), frozen.obj(assignment_path)
    scope = auth["scope"]
    _require(scope["environment"] == "app_server_simulation" and scope["experiment"] == hand.get("pilot_id", key)
             and assigned["scope"] == scope and referral_day <= _day(auth["enabled_at"][:10]) <= _day(assigned["day"]) <= day
             and referral_day < assigned["day"] <= hand["end_date"]
             and 0 < scope["maximum_yuan"] <= hand["budget_yuan"]
             and 0 < scope["maximum_assignments"] <= hand["max_assignments"],
             "pilot registration, scope or authorized capacity mismatch")
    _require(assignment_path.endswith("/" + assigned["day"] + ".json"), "assignment date/path mismatch")
    from xiaocao.live.book_b_capital import digest
    _require(assigned.get("sha256") == digest({k:v for k,v in assigned.items() if k != "sha256"}),
             "invalid APP assignment receipt")
    return refs


def weekly_state(plan: dict) -> dict | None:
    day = _day(plan["date"])
    if day < START:
        return None
    evidence = plan.get("data_evidence_review", {})
    manifest = evidence.get("input_manifest", {})
    answers = plan.get("strategy_insight_responses", {})
    _require(manifest.get("sha256") and answers.get("input_manifest_sha256") == manifest["sha256"]
             and evidence.get("as_of") == day, "use current frozen weekly manifest")
    frozen = _Frozen(manifest)
    frozen.manifest_sha = manifest["sha256"]
    frozen.report = evidence.get("mode_cash_review") or {}
    previous = inventory(frozen, day)
    _require(previous == evidence.get("strategy_insight_inventory"), "prior decisions do not match frozen ledger")
    discovery = answers.get("discovery", {})
    _require(_text(discovery.get("reason")), "explain new contradictions or why none emerged this week")
    frozen.refs(discovery.get("evidence"), day, current=True)
    new_ids = discovery.get("new_ids")
    _require(isinstance(new_ids, list) and all(isinstance(k,str) and ID.fullmatch(k) for k in new_ids)
             and all(not k.startswith("entry-cycle-") for k in new_ids) and len(new_ids) == len(set(new_ids)), "invalid new insight identities")
    open_items = previous["open"]
    _require(not (set(new_ids) & (set(open_items) | set(previous["retired"]))), "reuse existing identity only for follow-up")
    items = answers.get("items", {})
    _require(isinstance(items, dict) and set(items) == set(new_ids) | set(open_items),
             "unreviewed prior insight or unregistered discovery")
    states = {}
    for key, item in items.items():
        _require(isinstance(item, dict), "invalid weekly assessment")
        old = open_items.get(key, {})
        for field in ("thesis", "rival", "falsifier", "milestone", "owner", "reason"):
            _require(_text(item.get(field)), f"{key}: missing {field}")
        _require(not old or item["thesis"] == old["thesis"], "keep registered thesis; use new ID for changed claim")
        _require(_day(item["next_review"]) > day, "next review must be in the future")
        frozen.refs(item.get("evidence"), day, current=True)
        action = item.get("disposition")
        _require(action in ACTIONS, "invalid research disposition")
        if any(gap.startswith(("prior_ledger_missing","unreadable_prior_","conflicting_prior_")) for gap in previous["gaps"]):
            _require(action not in {"retire", "refer_app_review", "monitor_app_pilot"},
                     "reconcile historical ownership before closure or APP transition")

        state = {k: item[k] for k in ("thesis", "rival", "falsifier", "milestone", "owner", "reason",
                                        "next_review", "evidence", "disposition")}
        state["first_seen"] = old.get("first_seen", day)
        if "registration_sha256" in old:
            state["registration_sha256"] = old["registration_sha256"]
        trial = old.get("trial")
        if "trial" in item:
            _require(trial is not None and trial == item["trial"], "weekly disposition cannot register or alter a strategy protocol")
        if trial:
            state["trial"] = trial
            state["trial_registered_at"] = old.get("trial_registered_at", day)
        qualification = None
        prior_handoff = old.get("handoff")
        if "fixed_decision" in old:
            state["fixed_decision"] = old["fixed_decision"]
        if key == SEED and "trial" in old and day >= trial["decision_date"]:
            try:
                if day == trial["decision_date"]:
                    qualification = _qualification(frozen, old, day, evidence)
                else:
                    fixed = old.get("fixed_decision") or {}
                    _require(fixed.get("as_of") == trial["decision_date"] and fixed.get("qualification"),
                             "fixed decision evidence absent or did not pass; new disjoint registration required")
                    qualification = fixed["qualification"]
                live = evidence["mode_cash_review"]
                _require(live["status"] == "observed" and live["as_of"] == day, "current funded evidence incomplete")
                for cost in ("normal","stress"):
                    current = live["post_registration"]["costs"][cost]["mode_cash"]
                    _require(current["delta_pp"] > 0 and current["delta_ex_best_pp"] > 0
                             and current["max_drawdown_pct"] <= min(trial["max_drawdown_pct"],
                                                                    live["costs"][cost]["original"]["max_drawdown_pct"]),
                             "current cost, drawdown or ex-best check failed")
                if day == trial["decision_date"]:
                    state["fixed_decision"] = {"as_of": day, "qualification": qualification}
            except (KeyError, TypeError, ValueError, IndexError, ArithmeticError) as exc:
                qualification = None
                state["decision_blocker"] = str(exc)
                if day == trial["decision_date"]:
                    state["fixed_decision"] = {"as_of": day, "qualification": None, "blocker": str(exc)}
        elif trial and key != SEED and day >= trial["decision_date"]:
            state["decision_blocker"] = "专项资金检验待核，按 §10 转交研究提案"
            _require(action in {"propose_protocol_review", "repair_evidence", "retire", "hold_app_pilot"},
                     "due study requires a protocol review or specific evidence/operating hold")
        if "native_milestone_sha256" in old:
            state["native_milestone_sha256"] = old["native_milestone_sha256"]
        native = previous["native_due"].get(key)
        if native:
            state["native_milestone_sha256"] = native["milestone_sha256"]
            answer = plan.get("entry_cycle_responses", {}).get(native["study"], {})
            allowed = {"refer_bounded_pilot": {"refer_app_review", "monitor_app_pilot", "hold_app_pilot"},
                       "hold_pilot": {"hold_app_pilot"}, "retire": {"retire"}}
            _require(action in allowed.get(answer.get("disposition"), set())
                     and answer.get("source_sha256") == native["source_sha256"],
                     "native transition must match the fixed study owner's current disposition")
            qualification = native
        if key in previous["native_gaps"]:
            finding = previous["native_gaps"][key]
            answer = plan.get("entry_cycle_responses", {}).get(finding["study"], {})
            _require(action in {"repair_evidence","hold_app_pilot","retire"} and answer.get("disposition") != "refer_bounded_pilot",
                     "native evidence gap requires reconciliation, hold or retirement")
            state["decision_blocker"] = finding["reason"]
        if qualification:
            state["eligible_review"] = qualification
            _require(action in {"refer_app_review","monitor_app_pilot","hold_app_pilot","retire"},
                     "a qualified study needs a referral or a reasoned hold/retirement now")
        if key == SEED and "trial" not in state and action != "retire":
            _require(_text(item.get("registration_blocker")), "register mode-cash or record the concrete registration blocker")
            state["registration_blocker"] = item["registration_blocker"]
        if action == "propose_protocol_review":
            _require(not prior_handoff and _text(item.get("protocol_work")), "name the protocol-specific comparison to verify")
            state["protocol_work"] = item["protocol_work"]
        if action == "refer_app_review":
            _require(qualification, "APP review requires qualified frozen funded evidence")
            if prior_handoff:
                _require(item.get("handoff", prior_handoff) == prior_handoff, "existing APP handoff cannot be renewed or enlarged")
                _check_pilot_window(frozen, key, prior_handoff, day)
                state["handoff"], state["referred_at"] = prior_handoff, old["referred_at"]
            else:
                state["handoff"] = _handoff(item, day)
                _require(state["handoff"].get("pilot_id", key) == key, "APP pilot identity must match registered insight")
                _check_pilot_window(frozen, key, state["handoff"], day)
                state["referred_at"] = day
        elif prior_handoff:
            state["handoff"] = prior_handoff
            state["referred_at"] = old["referred_at"]
            _require(action in {"monitor_app_pilot", "hold_app_pilot", "retire"}, "previous handoff needs follow-up")
        if action == "monitor_app_pilot":
            _require(qualification, "current eligibility lost: report exposures and hold new pilot entries")
            _require(prior_handoff and day <= prior_handoff["end_date"], "prior bounded handoff within its term required")
            state["pilot_refs"] = _pilot_observation(frozen, item, key, prior_handoff, day, old["referred_at"])
        states[key] = state
    return {"schema_version": 1, "authority": 0, "as_of": day, "input_manifest_sha256": manifest["sha256"],
            "discovery": {k: discovery[k] for k in ("reason","new_ids","evidence")},
            "prior_gaps": previous["gaps"], "items": states}


def render(state: dict | None) -> list[str]:
    if not state:
        return []
    names = dict(continue_paper="继续 Paper 独立对照", repair_evidence="补证后再判", retire="结束跟踪",
                 refer_app_review="转交 APP 仿真试点评审", monitor_app_pilot="已有 APP 分配，跟踪成交与对照",
                 hold_app_pilot="暂缓新增 APP 试点", propose_protocol_review="转交 §10 研究提案")
    lines = ["", "## 投资判断与下一次验证", "", f"- 本周新观察：{state['discovery']['reason']}"]
    for key, item in state["items"].items():
        lines += [f"- {key}｜{item['thesis']}  本周{names[item['disposition']]}。{item['reason']}",
                  f"  - 其他解释：{item['rival']}  可证伪条件：{item['falsifier']}",
                  f"  - 下次判断：{item['milestone']}  {item['owner']}，{item['next_review']}。"]
        if item.get("protocol_work"):
            lines.append(f"  - 专项研究交接：{item['protocol_work']}")
        if item.get("registration_blocker"):
            lines.append(f"  - 登记所缺条件：{item['registration_blocker']}")
        if item.get("decision_blocker"):
            lines.append(f"  - 到期所缺证据：{item['decision_blocker']}")
        if item.get("handoff"):
            h = item["handoff"]
            lines.append(f"  - APP 试点交接：{h['app_owner']}，预算 {h['budget_yuan']} 元，最多 "
                         f"{h['max_assignments']} 次，截至 {h['end_date']}；影子 {h['paired_shadow']}；停试 {h['stop']}。")
    return lines
