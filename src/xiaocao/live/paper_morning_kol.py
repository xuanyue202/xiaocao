"""KOL support inside the original paper rendezvous, outside ledger writes."""
from __future__ import annotations

import json
import hashlib
import math
import os
import signal
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from xiaocao.kol import opening_preparation as preparation
from xiaocao.kol.trading_context import TradingContextError, build_trading_context, write_trading_projection
from xiaocao.kol.trading_decision import read_json
from xiaocao.runner_recovery import _write
from xiaocao.utils.trading_session import A_SHARE_TZ
from . import kol_policy, paper_decision_support as paper
from .morning_bundle import read_consumed_rows
from .runtime_snapshot import operational_root


def owner_binding(run_dir: Path, date: str) -> dict:
    manifest = read_json(run_dir / "manifest.json")
    binding = {"trade_date": date, "automation_id": manifest.get("automation_id"),
               "owner_thread_id": manifest.get("thread_id"), "run_id": manifest.get("run_id")}
    if (manifest.get("market_date") != date or manifest.get("run_id") != run_dir.name
            or binding["automation_id"] != "xiaocao-daily-morning-execution"
            or binding["automation_id"] != os.environ.get("CODEX_AUTOMATION_ID")
            or not binding["owner_thread_id"] or binding["owner_thread_id"] != os.environ.get("CODEX_THREAD_ID")):
        raise ValueError("PAPER_KOL_ORIGINAL_OWNER_REQUIRED")
    return binding


def write_once(path: Path, value: dict) -> None:
    if path.exists():
        if path.is_symlink() or read_json(path) != value:
            raise ValueError("PAPER_KOL_IMMUTABILITY_VIOLATION")
    else:
        _write(path, value)


def register_preparation(root: Path, path: Path, prepared: dict) -> None:
    """Original parent publishes only its own pre-09:20 support reference."""
    binding = prepared["binding"]
    run_id = binding["run_id"]
    if Path(run_id).name != run_id:
        raise ValueError("PAPER_KOL_RUN_ID_INVALID")
    run_dir = root / "output/live/auto/runs" / run_id
    if owner_binding(run_dir, binding["trade_date"]) != binding:
        raise ValueError("PAPER_KOL_PREPARATION_OWNER_MISMATCH")
    write_once(run_dir / "kol-preparation.json", {"binding": binding,
        "preparation_path": str(path.resolve()), "preparation_sha256": prepared["preparation_sha256"]})


def _read_account_preview(root: Path) -> tuple[dict, dict]:
    """Read/mark consistent paper B facts; no risk-head or account writes."""
    from xiaocao.api.client import XiaocaoClient
    def read():
        paths = (root / 'output/live/paper_account.json', root / 'output/live/positions.jsonl')
        raw = [path.read_bytes() if path.exists() else b'' for path in paths]
        account = read_json(paths[0])
        positions = [json.loads(line) for line in raw[1].decode().splitlines()
                     if line.strip() and not line.lstrip().startswith('#')]
        # Legacy optional model scores are unavailable, not economic NaN values.
        # Preserve exact ledger bytes for concurrency checks and leave every
        # quantity, cash, price and fee field to the existing strict risk gate.
        for row in positions:
            for key in ('k_score', 'p_score'):
                value = row.get(key)
                if isinstance(value, float) and not math.isfinite(value):
                    row[key] = None
        preparation.canonical_sha256([account, positions])
        return account, positions, [hashlib.sha256(item).hexdigest() for item in raw]
    with paper.paper_ledger_lock(root):
        account, positions, initial_hash = read()
    marks = paper.fetch_paper_marks(XiaocaoClient(timeout=3, retries=0), positions)
    with paper.paper_ledger_lock(root):
        current = read()
        if current[2] != initial_hash:
            raise ValueError("PAPER_KOL_ACCOUNT_CHANGED_DURING_MARKS")
        observed = datetime.now(A_SHARE_TZ)
        risk = paper.evaluate_paper_risk(root, account, positions, now=observed,
                                       mark_provider=lambda code: marks.get(code, {}), persist=False)
    return {"account": account, "positions": paper._open_lots(positions), "marks": marks,
            "ledger_byte_hashes": initial_hash,
            "observed_at": observed.isoformat(), "authority": "preview_only"}, risk


class _PreviewTerminated(BaseException):
    pass


def account_preview(root: Path, *, deadline: datetime) -> tuple[dict, dict]:
    """Bound locks, market reads and their helper children to the original wait.

    The disposable process only reads account state and evaluates persist=False.
    An isolated process group lets timeout cleanup include Keychain helpers,
    while the original supervisor/writer and its leases remain untouched.
    """
    remaining = (deadline - datetime.now(A_SHARE_TZ)).total_seconds()
    if remaining <= 0:
        raise ValueError("PAPER_KOL_PREVIEW_DEADLINE")
    previous = signal.getsignal(signal.SIGTERM)
    if previous != signal.SIG_DFL:
        raise ValueError("PAPER_KOL_PREVIEW_OWNER_SIGNAL_HANDLER_UNSUPPORTED")
    def terminate(signum, frame):
        raise _PreviewTerminated()
    # Block termination only across child creation/handler installation. The
    # child unblocks it at startup; there is no launch-to-registration orphan gap.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        with subprocess.Popen([sys.executable, "-m", __name__, str(root.resolve()), deadline.isoformat()],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True) as child:
            try:
                signal.signal(signal.SIGTERM, terminate)
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
                stdout, stderr = child.communicate(timeout=max(0, (deadline - datetime.now(A_SHARE_TZ)).total_seconds()))
            except BaseException as exc:
                # Only this read-only child's newly created group, never our owner.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # The child's own absolute alarm can win the kill race on
                    # macOS. Reap that exact child; never signal another group.
                    child.wait(timeout=0.2)
                child.communicate()
                if isinstance(exc, _PreviewTerminated):
                    signal.signal(signal.SIGTERM, previous)
                    signal.raise_signal(signal.SIGTERM)
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise ValueError("PAPER_KOL_PREVIEW_DEADLINE") from None
                raise
            if datetime.now(A_SHARE_TZ) >= deadline:
                raise ValueError("PAPER_KOL_PREVIEW_DEADLINE")
            if child.returncode:
                # The child emits fixed error metadata only, never account data
                # or arbitrary exception text. Keep it outside stdout JSON.
                try:
                    reported = json.loads(stderr)
                    if (not isinstance(reported, dict) or reported.get('code') != 'preview_read_failed'
                            or not isinstance(reported.get('exception_type'), str)
                            or not reported['exception_type'].isidentifier()):
                        raise ValueError('unrecognized child diagnostic')
                    diagnostic = {key: reported[key] for key in ('code', 'exception_type')}
                except (ValueError, KeyError):
                    diagnostic = {'code': 'unstructured_child_error',
                                  'stderr_sha256': hashlib.sha256(stderr.encode()).hexdigest()}
                error = {'event': 'paper_kol_preview_failed', 'returncode': child.returncode,
                         'diagnostic': diagnostic}
                print(json.dumps(error, sort_keys=True), file=sys.stderr, flush=True)
                raise ValueError("PAPER_KOL_PREVIEW_UNAVAILABLE")
    finally:
        signal.signal(signal.SIGTERM, previous)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    facts, risk = json.loads(stdout)
    if facts.get("authority") != "preview_only" or risk.get("authority") != "preview_only":
        raise ValueError("PAPER_KOL_PREVIEW_AUTHORITY_INVALID")
    return facts, risk


class PaperKolReview:
    """One support state machine driven by the original intelligence wait loop."""
    def __init__(self, root: Path, run_dir: Path, date: str, freeze: dict,
                 *, now=None, preview=account_preview, emit=None, budget_seconds=120.0):
        self.root, self.run_dir, self.date = root, run_dir, date
        self.now = now or (lambda: datetime.now(A_SHARE_TZ))
        self.emit = emit or (lambda value: print(json.dumps(value, ensure_ascii=False), flush=True))
        self.path = run_dir / "paper-kol-review.receipt.json"
        self.binding = owner_binding(run_dir, date)
        self.freeze = freeze
        self.request = None
        self.receipt = None
        if self.path.exists():
            self.receipt = read_support(self.path, date, freeze, run_dir)
            return
        self.started = self.now()
        if not math.isfinite(budget_seconds) or budget_seconds < 0:
            raise ValueError("PAPER_KOL_INVALID_ORIGINAL_BUDGET")
        from .morning_support import CURRENT_CONDITIONAL, opening_cutoff
        self.judgment_mode = CURRENT_CONDITIONAL
        self.cutoff = min(self.started + timedelta(seconds=min(120, budget_seconds)),
                          opening_cutoff(date, mode=self.judgment_mode))
        try:
            self._start(preview)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            reason = str(exc) if isinstance(exc, TradingContextError) or str(exc).startswith(("PAPER_KOL_", "KOL_PREPARATION_")) else type(exc).__name__
            self._finish("deferred", "PAPER_KOL_SUPPORT_UNAVAILABLE:" + reason)

    def _start(self, preview):
        if self.now() >= self.cutoff:
            self._finish("deferred", "PAPER_KOL_CUTOFF_REACHED")
            return
        state_root = operational_root(self.root)
        legacy = self.run_dir / 'kol-preparation.json'
        use_legacy = legacy.exists() or legacy.is_symlink()
        if use_legacy:
            if legacy.is_symlink():
                raise ValueError('PAPER_KOL_PREPARATION_REFERENCE_SYMLINK')
            ready = read_json(legacy)
            preparation_path = Path(ready['preparation_path'])
            prepared = preparation.read_preparation(preparation_path, now=self.now())
            if (ready['binding'] != self.binding or prepared['binding'] != self.binding
                    or ready['preparation_sha256'] != prepared['preparation_sha256']):
                raise ValueError('PAPER_KOL_PREPARATION_OWNER_MISMATCH')
        else:
            from xiaocao.kol.selection_preview import registered_preparation
            shared = registered_preparation(state_root, self.date, now=self.now(),
                                            judgment_mode=self.judgment_mode)
            if shared is None:
                self._finish('deferred', 'PAPER_KOL_SHARED_PREPARATION_UNAVAILABLE')
                return
            preparation_path, prepared = shared
        summary = write_trading_projection(build_trading_context(repo_root=state_root,
            read_report_ids=[], include_report_bodies=False,
            history_fresh_through=self.date + "T11:30:00+08:00"), repo_root=state_root)
        inputs = preparation.input_payload(summary, binding=self.binding, repo_root=state_root)
        input_path = preparation.write_artifact(self.run_dir, inputs, ".kol-inputs.json")
        adoption_path = None
        if not use_legacy:
            from xiaocao.kol.preparation_adoption import adoption
            adopted = adoption(preparation_path, input_path, now=self.now(), judgment_mode=self.judgment_mode)
            adoption_path = self.run_dir / 'kol-preparation-adoption.json'
            write_once(adoption_path, adopted)
        facts, risk = preview(self.root, deadline=self.cutoff)
        if self.now() >= self.cutoff:
            raise ValueError("PAPER_KOL_PREVIEW_DEADLINE")
        if risk["deploy_factor"] <= 0:
            self._finish("not_required", "PAPER_ACCOUNT_RISK_BLOCKS_BUY")
            return
        rows = read_consumed_rows(self.freeze, self.date, live_dir=self.root / "output/live")
        request = {"trade_date": self.date, "runtime": "paper", "binding": self.binding,
            "requested_at": self.started.isoformat(), "review_wait_until": self.cutoff.isoformat(),
            "entry_deadline": self.cutoff.isoformat(), "max_wait_seconds": max(0, (self.cutoff-self.started).total_seconds()),
            "freeze_sha256": self.freeze["snapshot_sha256"], "freeze": self.freeze,
            "strategy_sha": self.freeze["strategy_sha"], "candidates": rows,
            "account_facts": facts, "account_risk": risk}
        request['judgment_mode'] = self.judgment_mode
        request = preparation.normalized_review_facts(request)
        packet = preparation.opening_packet(preparation_path, input_path, request, now=self.now(),
                                            adoption_path=adoption_path)
        packet_path = preparation.write_artifact(self.run_dir, packet, ".kol-packet.json")
        request["kol_inputs"] = {"packet_path": str(packet_path), "packet_sha256": packet["packet_sha256"],
            "warm_worker": prepared["worker_id"] if adoption_path is None else None, "input_path": str(input_path)}
        request["dispatch_budget"] = {"observed_at": self.now().isoformat(),
            "total_remaining_seconds": max(0, (self.cutoff-self.now()).total_seconds()),
            "cutoff": self.cutoff.isoformat(), "includes": ["source_verification", "independent_review", "publication"]}
        digest = kol_policy.decision_sha256(request)
        self.request = {**request, "request_sha256": digest}
        path = self.run_dir / (digest + ".paper-kol-request.json")
        write_once(path, self.request)
        from .morning_dispatch import write_warm_dispatch
        dispatch_path = write_warm_dispatch(self.request, path, now=self.now())
        self.emit({"event": "paper_kol_review_requested", "trade_date": self.date,
                   "request_path": str(path), "request_sha256": digest,
                   "dispatch_path": str(dispatch_path) if dispatch_path else None})
        if dispatch_path:
            from .morning_dispatch import read_deferred_overlay
            deferred=read_deferred_overlay(dispatch_path,digest)
            if deferred is not None:
                self.deferred_overlay=deferred
                self.defer(deferred['reason'])

    def _finish(self, status: str, reason: str, policy=None):
        completed = self.now()
        value = {"schema_version": "paper-morning-kol-review.v1", "binding": self.binding,
            "judgment_mode": self.judgment_mode, "review_wait_until": self.cutoff.isoformat(),
            "trade_date": self.date, "freeze_sha256": self.freeze["snapshot_sha256"],
            "checkpoint_sha256": self.freeze.get("checkpoint_sha256"), "status": status, "reason": reason,
            "request_sha256": (self.request or {}).get("request_sha256"),
            "requested_at": self.started.isoformat(), "completed_at": completed.isoformat(),
            "entry_deadline": self.cutoff.isoformat(), "max_wait_seconds": max(0, (self.cutoff-self.started).total_seconds()),
            "waited_seconds": max(0, (completed-self.started).total_seconds()),
            "decision_sha256": (policy or {}).get("decision_sha256")}
        if getattr(self,'deferred_overlay',None) is not None:
            value['deferred_overlay']=self.deferred_overlay
        if getattr(self, 'support_outcome', None) is not None:
            value['support_outcome'] = self.support_outcome
        self.receipt = {**value, "receipt_sha256": kol_policy.decision_sha256(value)}
        write_once(self.path, self.receipt)

    def defer(self, reason: str) -> None:
        if self.receipt is None:
            self._finish("deferred", reason)

    def tick(self) -> bool:
        if self.receipt is not None:
            return True
        now = self.now()
        if now >= self.cutoff:
            self._finish("timed_out", "PAPER_KOL_ORIGINAL_CUTOFF")
            return True
        policy = kol_policy.load_decision(self.root / "output/live/kol_policy/decisions", "B", "paper", now)
        if policy['status'] == 'blocked':
            self._finish('blocked', policy['reason'])
            return True
        if policy["status"] == "validated":
            record = policy["record"]
            old = preparation.aware(record["decision"]["as_of"]) < self.started
            bound = all(record[key].get("morning_request_sha256") == self.request["request_sha256"]
                        for key in ("decision", "review"))
            if old or bound:
                if self.now() >= self.cutoff:
                    self._finish("timed_out", "PAPER_KOL_ORIGINAL_CUTOFF")
                    return True
                self._finish("validated", "REUSED_VALID_POLICY" if old else "PAPER_KOL_CURRENT_REQUEST_COMPLETED", policy)
                return True
        from .morning_support_outcome import read_outcome
        try:
            outcome = read_outcome(self.root / 'output/live/kol_policy/decisions', self.request, now=now)
        except (OSError, ValueError, KeyError, TypeError):
            outcome = None
        if outcome is not None:
            self.support_outcome = outcome
            self._finish('deferred', outcome['reason'])
            return True
        return False


def read_support(path: Path, date: str, freeze: dict, run_dir: Path) -> dict:
    value = read_json(path)
    if (path.resolve() != (run_dir / "paper-kol-review.receipt.json").resolve()
            or value.get("receipt_sha256") != kol_policy.decision_sha256({k:v for k,v in value.items() if k != "receipt_sha256"})
            or value.get("binding") != owner_binding(run_dir, date)
            or value.get("freeze_sha256") != freeze["snapshot_sha256"]
            or value.get("checkpoint_sha256") != freeze.get("checkpoint_sha256")):
        raise ValueError("PAPER_KOL_SUPPORT_RECEIPT_MISMATCH")
    return value


if __name__ == "__main__":
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    remaining = (preparation.aware(sys.argv[2]) - datetime.now(A_SHARE_TZ)).total_seconds()
    if remaining <= 0 or os.getpgrp() != os.getpid():
        raise SystemExit(2)
    # Also self-limit if the original owner dies without a catchable signal.
    signal.signal(signal.SIGALRM, lambda *_: os.killpg(os.getpgrp(), signal.SIGKILL))
    signal.setitimer(signal.ITIMER_REAL, remaining)
    try:
        print(json.dumps(_read_account_preview(Path(sys.argv[1])), ensure_ascii=False, allow_nan=False))
    except Exception as exc:
        print(json.dumps({'code': 'preview_read_failed', 'exception_type': type(exc).__name__}),
              file=sys.stderr, flush=True)
        raise SystemExit(2)
