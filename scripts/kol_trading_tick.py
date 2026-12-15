#!/usr/bin/env python3
"""Local KOL checkpoint gate: poll -> claimed work -> exact terminal ack.

Only production publication receipts, local Book B ownership and published KOL
decisions are read. No broker, MCP, raw capture scan, calendar query or business
writer runs here. The gate runs only at the four original sparse checkpoints;
source discovery and durable handoff belong to the local/remote KOL pipeline,
not to a blind five-minute Codex polling loop. A weekday slot is still only a
candidate, NOT proof of an open exchange; every consumer must validate its own
trading calendar and safety gates. Existing native writer locks and durable
plans take priority because a local precheck is not a transferred lock.

Each sparse checkpoint runs the existing paper/live monitors once FIRST,
protecting hard exits, then arranges any required semantic review from already
published receipts. Fresh decisions are consumed at a later sparse checkpoint,
never by rerunning a monitor within the same claim. A claim binds the Codex task
identity when available so a later checkpoint can check that owner once rather
than wait, rescan business state, or start another semantic worker. A claim
never expires: an interrupted or unknown business effect still requires exact
terminal reconciliation, never time-based clearing or replay.

ack asserts the entire claimed work completed or terminally degraded; it is
not an acknowledgement of dispatch. reconcile additionally records an explicit
user/root-agent terminal confirmation and its evidence reference. These are
auditable caller assertions, not authentication or permission to trade.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.kol.publication import PublicationLedger
from xiaocao.kol.trading_context import PRODUCTION_LEDGER_PATHS
from xiaocao.kol.morning_snapshot import (
    decision_input_fingerprint,
    read_current_live,
)
from xiaocao.live import kol_policy
from xiaocao.live.book_b_live_lifecycle import _validate_ownership_chain, open_execution_plan_ids
from xiaocao.live.book_b_live_morning import read_durable_live_plan_intent


ROOT = Path(__file__).resolve().parents[1]
STATE_RELATIVE_PATH = Path("output/live/kol_policy/ticks")
_CHINA = ZoneInfo("Asia/Shanghai")
_REGULAR = {"10:25", "10:55", "13:25", "13:55"}


class TickError(ValueError):
    pass


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _clock(now: datetime | None) -> datetime:
    result = now if now is not None else datetime.now(timezone.utc)
    if not isinstance(result, datetime) or result.utcoffset() is None:
        raise TickError("AWARE_CLOCK_REQUIRED")
    return result.astimezone(timezone.utc)


def _time(value: str) -> datetime:
    return _clock(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _result(status: str, reason: str, **fields) -> dict:
    return {"status": status, "reason": reason, "need_semantic_review": False,
            "regular_monitor": False, "decision_changed": False, **fields}


def _json(path: Path) -> dict:
    if path.is_symlink():
        raise TickError("SYMLINK_INPUT")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TickError("OBJECT_REQUIRED")
    return value


def _jsonl(path: Path) -> list[dict]:
    if path.is_symlink():
        raise TickError("SYMLINK_INPUT")
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if any(not isinstance(row, dict) for row in rows):
        raise TickError("ROW_OBJECT_REQUIRED")
    return rows


@contextmanager
def _locked(root: Path):
    directory = root / STATE_RELATIVE_PATH
    if directory.resolve() != directory:
        raise TickError("SYMLINK_STATE_DIRECTORY")
    # Persist newly created ancestors as well as the claim's final directory.
    missing = []
    path = directory
    while not path.exists():
        missing.append(path)
        path = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    for path in reversed(missing):
        _sync(path.parent)
    fd = os.open(directory / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield directory


def _sync(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _save(directory: Path, state: dict) -> None:
    value = {**state, "state_sha256": _digest(state)}
    fd, name = tempfile.mkstemp(prefix=".pending-", dir=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(_canonical(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(name, directory / "state.json")
    _sync(directory)


def _state(root: Path, directory: Path) -> dict:
    if any(directory.glob(".pending-*")):
        raise TickError("STATE_COMMIT_UNCERTAIN")
    path = directory / "state.json"
    if not path.exists():
        return {"schema_version": 1, "root": str(root), "claim": None, "last_ack": None,
                "cursor": {"fingerprint": _digest([]), "decision_fingerprint": _digest([]),
                           "morning_snapshot_fingerprint": _digest([]),
                           "morning_snapshot_status": "unseen",
                           "slot": None, "expired": []}}
    value = _json(path)
    claimed = value.pop("state_sha256", None)
    if claimed != _digest(value) or value.get("root") != str(root) or value.get("schema_version") != 1:
        raise TickError("STATE_HASH_OR_ROOT_MISMATCH")
    if value["claim"] is not None:
        claim = dict(value["claim"])
        token = claim.pop("token", None)
        if token != _digest(claim) or claim["root"] != str(root):
            raise TickError("CLAIM_HASH_MISMATCH")
    return value


def publication_fingerprint(root: Path, now: datetime) -> str:
    """Fixed production allowlist; raw/prepared/notification rows do not wake work."""
    published = []
    for relative in PRODUCTION_LEDGER_PATHS:
        path = root / relative
        if path.is_symlink():
            raise TickError("SYMLINK_LEDGER")
        for event in PublicationLedger(path.parent)._events_unlocked():
            if (event.get("event") == "publication_receipt"
                    and event.get("receipt", {}).get("recordState") in ("published", "superseded")):
                if _time(event["occurred_at"]) > now:
                    raise TickError("FUTURE_PUBLICATION")
                published.append([relative, event["event_id"]])
    return _digest(sorted(published))


def _open_runtimes(root: Path) -> set[str]:
    opened = set()
    for row in _jsonl(root / "output/live/positions.jsonl"):
        shares = row.get("shares")
        if (row.get("book") == "B" and row.get("exit_date") is None
                and row.get("exit_price") is None
                and type(shares) in (int, float) and 0 < shares < float("inf")):
            opened.add("paper")
    # Read the local ownership ledger, never a broker table or mixed account.
    path = root / "output/live/book_b_live_execution/book_b_ownership_evidence.jsonl"
    rows, _ = _validate_ownership_chain(_jsonl(path))
    balances: dict[str, int] = {}
    for row in rows:
        if row.get("logical_account_id") != "primary":
            raise TickError("LIVE_OWNERSHIP_ACCOUNT_MISMATCH")
        code = row["code"]
        balances[code] = balances.get(code, 0) + int(row["shares"]) * (1 if row["side"].upper() == "BUY" else -1)
        if balances[code] < 0:
            raise TickError("LIVE_OWNERSHIP_NEGATIVE")
    if any(balances.values()):
        opened.add("live")
    return opened


def _decision_inputs(root: Path, now: datetime) -> tuple[str, list[str]]:
    runtimes = _open_runtimes(root)
    store = root / "output/live/kol_policy/decisions"
    if not store.exists():
        return _digest([]), []
    if store.is_symlink():
        raise TickError("SYMLINK_POLICY")
    if not any(store.iterdir()):
        return _digest([]), []
    expired, fingerprints = [], []
    # A held writer must not turn a cheap tick into a blocking policy read.
    with (store / ".lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        # Reuse the policy store's complete hash/review/scope validation and
        # its exact current-check TTL; no alternate judgment schema lives here.
        records = kol_policy._records(store)
        for runtime in ("paper", "live"):
            candidates = [record for record in records
                          if record["decision"]["book"] == "B"
                          and record["decision"]["runtime"] in (runtime, "both")
                          and _time(record["decision"]["as_of"]) <= now
                          and _time(record["receipt"]["published_at"]) <= now]
            if not candidates:
                continue
            record = max(candidates, key=lambda item: (
                _time(item["decision"]["as_of"]), item["decision"]["runtime"] == runtime,
                item["decision"]["decision_id"],
            ))
            snapshot = kol_policy._snapshot(record, "B", runtime, now)
            fingerprints.append([runtime, record["record_sha256"]])
            if runtime in runtimes and snapshot["status"] == "expired":
                expired.append(runtime + ":" + record["record_sha256"])
    return _digest(sorted(fingerprints)), expired


def _recorded_plan_owners(state_root: Path, plans: dict) -> list[dict]:
    """Original archives supply provenance, never a new writer or order terminal."""
    evidence = []
    for plan_id, plan in plans.items():
        matches = []
        for path in (state_root / "runs/history").glob(plan.trade_date + "-*.json"):
            if path.is_symlink():
                continue
            raw = path.read_bytes()
            row = json.loads(raw)
            identity = row.get("runner_identity") or {}
            receipts = [*row.get("execution_receipts", []), *row.get("open_plan_reconciliations", [])]
            if (not row.get("recovery_of") and row.get("run_id") == path.stem
                    and plan_id in row.get("persisted_plan_ids", [])
                    and identity.get("automation_id") == "xiaocao-book-b-live-morning"
                    and identity.get("owner_thread_id")
                    and any(r.get("plan_id")==plan_id and r.get("plan_hash")==plan.plan_hash for r in receipts)):
                matches.append({"plan_id":plan_id,"plan_hash":plan.plan_hash,
                    "owner_thread_id":identity["owner_thread_id"],"runner_pid":identity.get("runner_pid"),
                    "original_runner_status":row.get("status"),"original_deadline":row.get("preparation_deadline"),
                    "archive_path":str(path.resolve()),"archive_sha256":hashlib.sha256(raw).hexdigest()})
        if len(matches) == 1:
            evidence.extend(matches)
    return evidence


def _live_owner(root: Path, *, trade_date: str) -> dict | None:
    """Read existing local fences only; never create locks in business stores."""
    state_root = root / "output/live/book_b_live_execution"
    account = hashlib.sha256(b"primary").hexdigest()[:24]
    paths = (state_root / "book_b_live_checkpoint.lock",
             state_root / "account_writer_locks" / f"account-{account}.lock")
    for path in paths:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return _result("no_op", "LIVE_WRITER_OWNS_CHECKPOINT")
    plans = open_execution_plan_ids(state_root)
    if plans:
        from xiaocao.live.book_b_live_lifecycle import load_execution_intents, read_execution_plan
        from xiaocao.live.book_b_live_recovery import prior_day_buy_exit_deferrals
        intents = {key: read_execution_plan(raw) for key, raw in load_execution_intents(state_root).items()}
        prior_buys = set(prior_day_buy_exit_deferrals(state_root, trade_date=trade_date))
        deferred = list(prior_buys)
        for plan_id in plans:
            plan = intents.get(plan_id)
            if (plan is not None and plan.side == "SELL" and plan.owned_lot_id
                    and datetime.fromisoformat(plan.trade_date).date().isoformat() < trade_date):
                deferred.append(plan_id)
        blocking = [plan_id for plan_id in plans if plan_id not in deferred]
        if not blocking:
            # Claim only the current monitors. They must obtain fresh APP facts
            # before evaluating an exit; these old claims remain untouched.
            return _result("deferred", "PRIOR_DAY_EXECUTION_RECONCILE_ONLY" if prior_buys
                           else "PRIOR_DAY_SELL_RECONCILE_ONLY",
                           deferred_reconcile_plan_ids=sorted(deferred), app_scope="owned_sell_only")
        # Old plans do not contain a task ID. Return their exact durable IDs
        # rather than implying an owner lookup is possible or inventing one.
        evidence = _recorded_plan_owners(state_root, {p:intents[p] for p in blocking if p in intents})
        owners = {row["owner_thread_id"] for row in evidence}
        proved = len(evidence) == len(blocking) and len(owners) == 1
        return _result("reconcile_required", "EXISTING_LIVE_PLAN_REQUIRES_OWNER",
                       plan_ids=blocking, state_dir=str(state_root),
                       owner_thread_id=next(iter(owners)) if proved else None,
                       owner_identity_status="recorded_original_owner" if proved else "unavailable",
                       original_owner_evidence=evidence, checkpoint_coverage={"paper":"not_run","app":"blocked"},
                       independent_paper_monitor="allowed_only_through_owned_paper_checkpoint",
                       recovery_action="reconcile_only")
    return None


def poll(root: Path = ROOT, *, now: datetime | None = None,
         owner_thread_id: str | None = None) -> dict:
    try:
        root, current = Path(root).resolve(), _clock(now)
        with _locked(root) as directory:
            state = _state(root, directory)
            if state["claim"] is not None:
                claim = state["claim"]
                return _result(
                    "reconcile_required",
                    "RUNNING_CLAIM",
                    token=claim["token"],
                    owner_thread_id=claim.get("owner_thread_id"),
                    claimed_at=claim["claimed_at"],
                )
            local = current.astimezone(_CHINA)
            if local.weekday() > 4:
                return _result("no_op", "OUTSIDE_CANDIDATE_WINDOW")
            slot = local.replace(minute=local.minute // 5 * 5, second=0, microsecond=0).isoformat()
            if slot[11:16] not in _REGULAR:
                return _result("no_op", "OUTSIDE_SPARSE_CHECKPOINT")
            cursor = state["cursor"]
            if cursor["slot"] is not None and slot <= cursor["slot"]:
                return _result("no_op", "SLOT_ALREADY_ACKNOWLEDGED")
            paper_path = directory / "paper_checkpoints" / (slot.replace(":", "") + ".json")
            if paper_path.exists():
                prior = _json(paper_path)
                return _result("reconcile_required", "PAPER_ONLY_CHECKPOINT_RECORDED",
                    paper_checkpoint_path=str(paper_path),
                    checkpoint_coverage={"paper":prior.get("status", "unproved"), "app":"blocked"})
            owner = _live_owner(root, trade_date=local.date().isoformat())
            if owner is not None and owner["status"] != "deferred":
                return owner
            fingerprint = publication_fingerprint(root, current)
            decision_fingerprint, stale = _decision_inputs(root, current)
            morning_snapshot = read_current_live(
                local.date().isoformat(), as_of=current
            )
            morning_fingerprint = decision_input_fingerprint(morning_snapshot)
            previous_morning_fingerprint = cursor.get(
                "morning_snapshot_fingerprint", _digest([])
            )
            previous_morning_status = cursor.get("morning_snapshot_status", "unseen")
            morning_changed = morning_fingerprint != previous_morning_fingerprint
            expired = sorted(set(stale) - set(cursor["expired"]))
            decision_changed = decision_fingerprint != cursor.get("decision_fingerprint", _digest([]))
            regular = True
            # A newly available full replacement wakes semantic review.  Once
            # one has been consumed, its later expiry/conflict also wakes the
            # fallback review; an initial ordinary "missing" state does not.
            morning_semantic = morning_changed and (
                morning_snapshot.get("status") == "available"
                or previous_morning_status == "available"
            )
            semantic = fingerprint != cursor["fingerprint"] or bool(expired)
            claim = {"root": str(root), "nonce": uuid.uuid4().hex, "claimed_at": current.isoformat(),
                     "cadence_slot": slot, "fingerprint": fingerprint, "expired": expired,
                     "decision_fingerprint": decision_fingerprint, "decision_changed": decision_changed,
                     "morning_snapshot_fingerprint": morning_fingerprint,
                     "morning_snapshot_status": morning_snapshot.get("status"),
                     "morning_snapshot_content_sha256":
                         (morning_snapshot.get("source") or {}).get("content_sha256"),
                     "morning_snapshot_changed": morning_changed,
                     "morning_observation_required": morning_semantic,
                     "need_semantic_review": semantic, "regular_monitor": regular,
                     "deferred_reconcile_plan_ids": (owner or {}).get("deferred_reconcile_plan_ids", []),
                     "owner_thread_id": owner_thread_id.strip() if owner_thread_id else None}
            claim["token"] = _digest(claim)
            state["claim"] = claim
            _save(directory, state)
            result = _result("run", "CLAIMED", **{key: claim[key] for key in (
                "token", "cadence_slot", "fingerprint", "decision_fingerprint", "decision_changed",
                "morning_snapshot_fingerprint", "morning_snapshot_status",
                "morning_snapshot_content_sha256", "morning_snapshot_changed",
                "morning_observation_required",
                "need_semantic_review", "regular_monitor", "owner_thread_id", "deferred_reconcile_plan_ids")})
            if semantic:
                result['semantic_support'] = {
                    'after': 'original protective paper and APP checkpoints',
                    'command': ['scripts/kol_trading_context.py', 'shared', '--summary', '--root', str(root)],
                    'scope': 'reuse accepted source reasoning; review complete delta and current facts',
                    'authority': 0}
            if morning_semantic:
                result['morning_support'] = {
                    'after': 'original protective paper and APP checkpoints',
                    'morning_input_command': [
                        'scripts/kol_intraday_morning_input.py', '--date', local.date().isoformat(),
                        '--phase', 'sparse',
                        '--expected-fingerprint', morning_fingerprint,
                    ],
                    'morning_snapshot_fingerprint': morning_fingerprint,
                    'scope': 'private current-node observation; input decides whether a later formal consumer exists',
                    'authority': 0}
            return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return _result("reconcile_required", "LOCAL_GATE_READBACK_REQUIRED")


def _finish(root: Path, token: str, outcome: str, now: datetime | None,
            confirmation: dict | None) -> dict:
    try:
        root, current = Path(root).resolve(), _clock(now)
        if outcome not in ("completed", "degraded") or not isinstance(token, str) or len(token) != 64:
            raise TickError("INVALID_ACK")
        with _locked(root) as directory:
            state = _state(root, directory)
            last = state["last_ack"]
            if last is not None and last["token"] == token:
                if last["outcome"] != outcome:
                    raise TickError("ACK_OUTCOME_CONFLICT")
                return _result("no_op", "ALREADY_ACKNOWLEDGED", token=token, outcome=outcome)
            claim = state["claim"]
            if claim is None or token != claim["token"] or current < _time(claim["claimed_at"]):
                raise TickError("EXACT_CLAIM_REQUIRED")
            state["cursor"] = {"fingerprint": claim["fingerprint"], "slot": claim["cadence_slot"],
                               "decision_fingerprint": claim.get("decision_fingerprint", state["cursor"].get("decision_fingerprint", _digest([]))),
                               "morning_snapshot_fingerprint": claim.get("morning_snapshot_fingerprint", state["cursor"].get("morning_snapshot_fingerprint", _digest([]))),
                               "morning_snapshot_status": claim.get("morning_snapshot_status", state["cursor"].get("morning_snapshot_status", "unseen")),
                               "expired": sorted(set(state["cursor"]["expired"]) | set(claim["expired"]))}
            state["last_ack"] = {"token": token, "outcome": outcome, "acknowledged_at": current.isoformat(),
                                 "claim": claim, "confirmation": confirmation}
            state["claim"] = None
            _save(directory, state)
            return _result("no_op", "ACKNOWLEDGED", token=token, outcome=outcome)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return _result("reconcile_required", "EXACT_TERMINAL_ACK_REQUIRED")


def ack(root: Path, *, token: str, outcome: str, now: datetime | None = None) -> dict:
    return _finish(root, token, outcome, now, None)


def reconcile(root: Path, *, token: str, outcome: str, confirmed_by: str,
              evidence_ref: str, now: datetime | None = None) -> dict:
    if confirmed_by not in ("user", "root") or not isinstance(evidence_ref, str) or not evidence_ref.strip():
        return _result("reconcile_required", "EXPLICIT_TERMINAL_CONFIRMATION_REQUIRED")
    return _finish(root, token, outcome, now, {"confirmed_by": confirmed_by, "evidence_ref": evidence_ref})



def run_independent_paper(root: Path, result: dict, *, now: datetime | None = None) -> dict:
    """One durable Paper checkpoint; an APP order fence grants no APP/KOL action."""
    if result.get("reason") != "EXISTING_LIVE_PLAN_REQUIRES_OWNER":
        return result
    from xiaocao.automation_run import validate_scheduler_header
    root, current = Path(root).resolve(), _clock(now)
    local = current.astimezone(_CHINA)
    identity = validate_scheduler_header("xiaocao-intraday-monitor-05", date=local.date().isoformat())
    if local.weekday() > 4 or local.replace(minute=local.minute // 5 * 5).strftime("%H:%M") not in _REGULAR:
        raise TickError("PAPER_CHECKPOINT_EXACT_SLOT_REQUIRED")
    slot = local.replace(minute=local.minute // 5 * 5, second=0, microsecond=0).isoformat()
    with _locked(root) as directory:
        state = _state(root, directory)
        if state["claim"] is not None:
            raise TickError("PAPER_CHECKPOINT_TICK_CLAIM_CONFLICT")
        # Recheck the fence after the model/tool gap; no effects if it changed.
        fresh = _live_owner(root, trade_date=local.date().isoformat())
        if not fresh or fresh.get("reason") != result["reason"] or fresh.get("plan_ids") != result.get("plan_ids"):
            raise TickError("PAPER_CHECKPOINT_APP_FENCE_CHANGED")
        if state["cursor"]["slot"] is not None and slot <= state["cursor"]["slot"]:
            raise TickError("PAPER_CHECKPOINT_SLOT_ALREADY_ACKNOWLEDGED")
        path = directory / "paper_checkpoints" / (slot.replace(":", "") + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.resolve() != path.parent:
            raise TickError("SYMLINK_PAPER_CHECKPOINT_DIRECTORY")
        claim = {"schema_version":1, "status":"claimed", "slot":slot, "identity":identity,
                 "plan_ids":fresh["plan_ids"], "app":"blocked", "kol":"not_run", "research":"not_run",
                 "claimed_at":current.isoformat()}
        try:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(_canonical(claim).decode()+"\n"); handle.flush(); os.fsync(handle.fileno())
            _sync(path.parent)
        except FileExistsError:
            return {**result, "paper_checkpoint_path":str(path),
                    "checkpoint_coverage":{"paper":"already_claimed", "app":"blocked"}}
    # The original paper monitor independently enforces calendar and ledger gates.
    # No native command, semantic worker or tick ACK is reachable here.
    log_path = path.with_suffix(".log")
    try:
        with log_path.open("x", encoding="utf-8") as output:
            completed = subprocess.run([sys.executable, str(root/"scripts/live_monitor.py"), "--execute-sells"],
                cwd=root, stdout=output, stderr=subprocess.STDOUT, check=False)
        claim.update(status="completed" if completed.returncode == 0 else "failed",
                     exit_code=completed.returncode, completed_at=_clock(None).isoformat(), log_path=str(log_path))
    except Exception as exc:
        claim.update(status="unproved", reason=type(exc).__name__, completed_at=_clock(None).isoformat())
    # Retain the claim, including interruptions; never use its age to replay.
    temporary = path.with_suffix(".tmp")
    with temporary.open("x", encoding="utf-8") as handle:
        handle.write(_canonical(claim).decode()+"\n"); handle.flush(); os.fsync(handle.fileno())
    os.replace(temporary, path); _sync(path.parent)
    return {**result, "paper_checkpoint_path":str(path),
            "checkpoint_coverage":{"paper":claim["status"], "app":"blocked"}}

def _wait_for_sparse_checkpoint() -> None:
    """Absorb the scheduler's bounded early wake before the unchanged poll gate."""
    from xiaocao.utils.business_clock import wait_for_business_time

    local = _clock(None).astimezone(_CHINA)
    if local.weekday() > 4:
        return
    for slot in sorted(_REGULAR):
        target = time.fromisoformat(slot)
        deadline = datetime.combine(local.date(), target, tzinfo=_CHINA)
        if 0 < (deadline - local).total_seconds() <= 300:
            wait_for_business_time(local.date().isoformat(), target, now=lambda: _clock(None))
            return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("poll", "ack", "reconcile"):
        sub = commands.add_parser(command)
        sub.add_argument("--root", type=Path, default=ROOT)
        sub.add_argument("--now", help="Aware ISO clock; tests only, requires a separate --root")
        if command == "poll":
            sub.add_argument("--monitor-paper-on-app-fence", action="store_true")
        if command != "poll":
            sub.add_argument("--token", required=True)
            sub.add_argument("--outcome", choices=("completed", "degraded"), required=True)
        if command == "reconcile":
            sub.add_argument("--confirmed-by", choices=("user", "root"), required=True)
            sub.add_argument("--evidence-ref", required=True)
    args = parser.parse_args(argv)
    try:
        if args.now is not None and args.root.resolve() == ROOT.resolve():
            raise TickError("TEST_CLOCK_REQUIRES_SEPARATE_ROOT")
        now = _time(args.now) if args.now is not None else None
        if args.command == "poll":
            if os.environ.get("CODEX_AUTOMATION_ID") is not None:
                from xiaocao.automation_run import validate_scheduler_header
                market_date = _clock(now).astimezone(_CHINA).date().isoformat()
                validate_scheduler_header("xiaocao-intraday-monitor-05", date=market_date)
                if now is None:
                    _wait_for_sparse_checkpoint()
                    now = _clock(None)
                    if now.astimezone(_CHINA).date().isoformat() != market_date:
                        raise TickError("BUSINESS_WAIT_SESSION_CHANGED")
            result = poll(
                args.root,
                now=now,
                owner_thread_id=os.environ.get("CODEX_THREAD_ID"),
            )
            if args.monitor_paper_on_app_fence:
                result = run_independent_paper(args.root, result, now=now)
        elif args.command == "ack":
            result = ack(args.root, token=args.token, outcome=args.outcome, now=now)
        else:
            result = reconcile(args.root, token=args.token, outcome=args.outcome, now=now,
                               confirmed_by=args.confirmed_by, evidence_ref=args.evidence_ref)
    except (ValueError, TypeError, AttributeError):
        result = _result("reconcile_required", "INVALID_CLI_CLOCK")
    print(_canonical(result).decode("utf-8"))
    return 2 if result["status"] == "reconcile_required" else 0


if __name__ == "__main__":
    raise SystemExit(main())
