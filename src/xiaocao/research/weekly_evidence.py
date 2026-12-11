"""Cache-only weekly evidence, with frozen bytes and conservative conclusions.

This is an observer. It never records a research verdict, promotes a strategy,
replays a trading day or imports a broker/API client. Comparison JSON is a saved
research artifact, not a new selector: all three options must cover the same
predeclared sample, budget, frozen candidates and chronological OOS split.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from xiaocao.research import breakout_coverage, paper_reserve_coverage, weekly_insights, weekly_mode_cash
from xiaocao.research import guards
from xiaocao.research import eod_feedback
from xiaocao.research.paper_fill_evidence import WINDOW_BASES, classify_paper_fill as _fill_class
from xiaocao.research.weekly_production_adapter import (
    build_production_observations, render_production_observations,
)

DAY_PAIR = 'output/research/entry_clock_forward/day_limit_pair/'
SPLIT_PILOT = 'output/live/book_b_live_execution/entry_clock_pilot/'
# Both studies were registered together on this date under Contract §4a.
DAY_PAIR_REGISTERED = dt.date(2026, 11, 28)
DAY_PAIR_STUDIES = {"app_split": "APP 原单拆出 100 股", "relay_walkdown": "封板顺延对现金"}
FORWARD_REVIEWS = 'output/research/entry_clock_forward/reviews/*.json'
RISK_REVIEWS = 'output/research/entry_clock_forward/risk_reviews/*.json'
PAUSE_OBSERVATIONS = 'output/research/pause_opportunities/'
CARRY_OBSERVATIONS = 'output/research/pause_opportunities_carry/'
HOLD_OBSERVATIONS = 'output/research/entry_clock_forward/hold_exit/'
MORNING_CODES = Path('output/live/morning_sources/normalized')
PEER_SOURCES = ('pool:dixi', 'pool:jieli', 'pool:qibao', 'sort:38')

RISK_SOURCE_PATTERNS = (
    PAUSE_OBSERVATIONS + 'registration.json', PAUSE_OBSERVATIONS + 'days/*.json',
    CARRY_OBSERVATIONS + 'registration.json', CARRY_OBSERVATIONS + 'days/*.json',
    CARRY_OBSERVATIONS + 'anchors/*.json', HOLD_OBSERVATIONS + 'registration.json',
    HOLD_OBSERVATIONS + 'closing/*.json', HOLD_OBSERVATIONS + 'quotes/*/*.json',
    HOLD_OBSERVATIONS + 'calendar/*.json', HOLD_OBSERVATIONS + 'reconciled_closing/*.json',
)

OPTIONS = ('baseline_no_kol', 'current_bounded', 'kol_challenger')
PATTERNS = (
    RISK_REVIEWS, *RISK_SOURCE_PATTERNS,
    SPLIT_PILOT + "authorization.json", SPLIT_PILOT + "assignments/*.json", SPLIT_PILOT + "pause",
    DAY_PAIR + "registration.json", DAY_PAIR + "*.close.json", DAY_PAIR + "*.morning.json",
    DAY_PAIR + "split_evidence/*.json", DAY_PAIR + "*.relay-decision.json", DAY_PAIR + "*.relay-entry.json",
    "output/research/entry_clock_forward/pool_observations/*/0932.json",
    eod_feedback.DAILY_PATTERN, eod_feedback.WEEKLY_LEDGER, FORWARD_REVIEWS, 'output/research/entry_clock_forward/registration.json',
    'output/research/entry_clock_forward/closed_sessions/*.json',
    'kronos_screen/HYPOTHESES.jsonl',
    'reference/experience/xiaocao_hypotheses.jsonl',
    'reference/experience/research_protocols.yaml',
    'docs/research/2026-11-29-batch-and-entry-followup.md',
    'output/research/relay_walkdown_20261128/books.json',
    'output/research/return_review_20261128/second_look.json',
    'reference/experience/distill_action_log.jsonl',
    'output/research/runs/*/manifest.json',
    'output/research/runs/*/trades.jsonl',
    'output/research/runs/*/verdict.json',
    'output/research/weekly_comparison*.json',
    'output/research/paper_vs_market_*.md',
    'output/research/shortline_comparisons/*.json',
    'output/research/shortline_experiments/*/*.json',
    'output/research/app_b_forward/protocol.json', 'output/research/app_b_forward/performance.json',
    'output/research/app_b_forward/app_lifecycle.json',
    'output/live/positions.jsonl', 'output/live/paper_trades.jsonl',
    'output/live/paper_holdings_snapshots.jsonl', 'output/live/signal_snapshots.jsonl',
    'output/live/pnl_decompose.csv',
    'output/live/posture_calibration.jsonl', 'output/live/exit_calibration.jsonl',
    'output/live/book_b_live_execution/plan_intents/*.json', 'output/live/book_b_live_execution/events.jsonl',
    'output/live/book_b_live_execution/book_b_ownership_evidence.jsonl',
    'output/live/book_b_live_execution/capital_flows.jsonl',
    'output/live/book_b_live_execution/accounting_reports/*.json',
)


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _date(value: Any) -> str | None:
    try:
        return dt.date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def _proof_time(value: Any) -> dt.datetime:
    """Comparison proof requires a real offset; legacy naive clocks stay observations."""
    result = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError('explicit timezone required for point-in-time proof')
    return result


def _rows(data: bytes, path: str) -> list[dict]:
    if path.endswith('.jsonl'):
        rows = [json.loads(line) for line in data.decode().splitlines() if line.strip()]
    else:
        value = json.loads(data)
        rows = value if isinstance(value, list) else [value]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError('records must be objects')
    return rows


def _peer_source_paths(root: Path, as_of: dt.date):
    """Freeze this week's morning originals and a bounded lookback for its prior session."""
    if as_of < dt.date(2026, 11, 30):
        return
    live = Path('output/live')

    def local(relative, pointer=None):
        # A copied checkout may retain an absolute producer path. Only its exact
        # expected repo-relative suffix identifies a local file; never follow it.
        if pointer is not None:
            if not isinstance(pointer, str):
                return None
            ref = Path(pointer)
            if '..' in ref.parts or (ref.parts[-len(relative.parts):] != relative.parts
                                    if ref.is_absolute() else ref != relative):
                return None
        path = root / relative
        try:
            if path.resolve() == root.resolve() / relative and path.is_file():
                return path
        except (OSError, RuntimeError):
            pass
        return None

    def obj(path):
        try:
            value = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    monday = as_of - dt.timedelta(days=as_of.weekday())
    days = [(monday + dt.timedelta(days=i)).isoformat() for i in range(as_of.weekday() + 1)]
    prior = [(monday - dt.timedelta(days=i)).isoformat() for i in range(1, 15)]
    calendar = local(live / 'book_t_v2_trading_calendar.json')
    if calendar:
        coverage = obj(calendar)
        dates = breakout_coverage.open_dates(coverage, as_of)
        if dates:
            yield calendar
            if dates[0] < days[0] <= dates[-1]:
                prior = [d for d in dates if d < days[0]][-1:]
    for day in [*prior, *days]:
        ready = local(live / f'recommend_source_readiness_{day}.json')
        commit = local(live / f'morning_bundle_commit_{day}.json')
        if day in days:
            publication = local(live / f'morning_bundle_ready_{day}.json')
            if publication:
                yield publication
        receipts = []
        if ready:
            yield ready
            receipts.append(obj(ready))
        if commit:
            yield commit
            binding = obj(commit)
            pointer = binding.get('checkpoint_path')
            if isinstance(pointer, str) and re.fullmatch('[0-9a-f]{64}', Path(pointer).parent.name):
                checkpoint = local(live / 'morning_bundles' / day / Path(pointer).parent.name / 'checkpoint.json', pointer)
                if checkpoint:
                    yield checkpoint
                    capture = obj(checkpoint).get('capture')
                    if isinstance(capture, dict):
                        receipts.append(capture.get('source_readiness'))
        for receipt in receipts:
            if not isinstance(receipt, dict) or receipt.get('trade_date') != day:
                continue
            sources = receipt.get('sources')
            for row in sources if isinstance(sources, list) else ():
                if not isinstance(row, dict) or row.get('source') not in PEER_SOURCES or row.get('requested_date') != day:
                    continue
                digest = row.get('response_sha256')
                if isinstance(digest, str) and re.fullmatch('[0-9a-f]{64}', digest) and row.get('response_path'):
                    response = local(MORNING_CODES / (digest + '.json'), row['response_path'])
                    if response:
                        yield response


def _snapshot_bytes(relative: str, data: bytes, snapshot_dir: Path | None) -> dict:
    item = dict(path=relative, sha256=_hash(data), size_bytes=len(data), status='captured',
                record_count=None, first_date=None, last_date=None)
    if relative.endswith(('.json', '.jsonl')):
        try:
            if Path(relative).parent == MORNING_CODES:
                rows = json.loads(data)
                if item['sha256'] != Path(relative).stem or not isinstance(rows, list):
                    raise ValueError('invalid morning code list or response checksum')
                codes = [(r.get('code') or r.get('stockCode') or r.get('stockId'))
                         if isinstance(r, dict) else r for r in rows]
                if (not all(isinstance(c, str) and re.fullmatch(r'[0-9]{6}\.(XSHG|XSHE|BJSE)', c) for c in codes)
                        or len(set(codes)) != len(codes)):
                    raise ValueError('invalid or duplicate morning security codes')
                item['record_count'] = len(codes)
            else:
                rows = _rows(data, relative)
                dates = sorted(d for row in rows if (d := _date(row.get('date') or row.get('day')
                    or row.get('entry_date') or row.get('ts') or row.get('created_at'))))
                item.update(record_count=len(rows), first_date=dates[0] if dates else None,
                            last_date=dates[-1] if dates else None)
        except (ValueError, UnicodeError) as exc:
            item.update(status='invalid', error=str(exc))
    if snapshot_dir is not None:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        blob = snapshot_dir / item['sha256']
        try:
            with blob.open('xb') as stream:
                stream.write(data)
        except FileExistsError:
            if _hash(blob.read_bytes()) != item['sha256']:
                raise ValueError(f'content-addressed snapshot corrupted: {blob}')
        item['snapshot_path'] = str(blob.resolve())
    return item


def _referred_pilot_paths(root: Path, ledger: bytes, as_of: dt.date):
    """Follow the actual APP evidence families named by earlier weekly referrals."""
    ids = set()
    for line in ledger.splitlines():
        try:
            row = json.loads(line)
            day = dt.date.fromisoformat(row['date'])
            state = row.get('strategy_insights') or {}
            if day >= as_of or state.get('as_of') != day.isoformat() or state.get('authority') != 0:
                continue
            for key, item in state['items'].items():
                if (weekly_insights.ID.fullmatch(key) and item.get('handoff')
                        and dt.date.fromisoformat(item['referred_at']) <= day):
                    ids.add(key)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue  # The insight inventory reports malformed/ambiguous history.
    base = root / 'output/live/book_b_live_execution/strategy_pilots'
    for key in sorted(ids):
        folder = base / key
        for path in (folder/'authorization.json', folder/'pause', *sorted((folder/'assignments').glob('*.json'))):
            if path.is_file() and path.resolve() == root.resolve() / path.relative_to(root):
                yield path


def _capture(root: Path, snapshot_dir: Path | None, as_of: dt.date) -> tuple[dict, dict[str, bytes]]:
    files, contents, missing = [], {}, []
    paths_to_capture = list(paper_reserve_coverage.source_paths(root, as_of))
    paths_to_capture.extend(_peer_source_paths(root, as_of))
    patterns = PATTERNS
    if as_of >= dt.date(2026, 11, 30):
        patterns += ('output/live/decision_journal.jsonl', 'output/live/alerts.jsonl',
                     'output/live/daily_reconstructed.jsonl')
    if as_of.isoformat() >= weekly_insights.START:
        patterns += ('output/research/ytd_cash_20261130/comparison/without_jiheng.json',
                     'docs/research/2026-11-30-mode-cash.json')
    if as_of.isoformat() >= '2027-01-29':
        fixed = 'output/research/runs/mode-cash-forward-2027-01-29/'
        patterns += (fixed + 'pair.json', *(fixed + cost + '/' + artifact for cost in ('normal', 'stress')
                       for artifact in ('manifest.json', 'trades.jsonl', 'verdict.json')))
    for pattern in patterns:
        new_study = pattern == RISK_REVIEWS or pattern in RISK_SOURCE_PATTERNS
        if new_study and as_of < dt.date(2026, 11, 30):
            continue
        paths = sorted(p for p in root.glob(pattern) if p.is_file())
        if pattern == FORWARD_REVIEWS:
            paths = [p for p in paths if _date(p.stem) == p.stem and p.stem <= as_of.isoformat()][-1:]
        if new_study:
            paths = [p for p in paths if all(not _date(part) or _date(part) <= as_of.isoformat()
                     for part in p.relative_to(root).parts)]
        if not paths:
            missing.append(pattern)
        paths_to_capture.extend(paths)
    # Saved comparison/run artifacts can name inputs beyond the conventional
    # filenames. Capture only local research originals, never another checkout.
    for path in list(paths_to_capture):
        if (as_of.isoformat() >= weekly_insights.START and path == root / eod_feedback.WEEKLY_LEDGER
                and path.resolve() == root.resolve() / eod_feedback.WEEKLY_LEDGER):
            # Use these same ledger bytes in the frozen plan if another owner appends later.
            ledger_raw = path.read_bytes()
            relative = path.relative_to(root).as_posix()
            contents[relative] = ledger_raw
            files.append(_snapshot_bytes(relative, ledger_raw, snapshot_dir))
            paths_to_capture.extend(_referred_pilot_paths(root, ledger_raw, as_of))
        if path.match(FORWARD_REVIEWS):
            try:
                summary = json.loads(path.read_bytes())
                for digest in summary["source_hashes"].values():
                    if isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
                        evidence = path.parents[1] / "evidence" / (digest + ".json")
                        if evidence.is_file():
                            paths_to_capture.append(evidence)
                for name, study in summary["studies"].items():
                    fixed = study.get("fixed_decision", {})
                    if fixed and name in {"relay", "selected", "cold"}:
                        milestone = path.parents[1] / "milestones" / (name + "-40.json")
                        if milestone.is_file():
                            paths_to_capture.append(milestone)
                    for digest in fixed.get("source_hashes", {}).values():
                        if isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
                            evidence = path.parents[1] / "evidence" / (digest + ".json")
                            if evidence.is_file():
                                paths_to_capture.append(evidence)
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        if path.match(eod_feedback.DAILY_PATTERN):
            try:
                for ref in eod_feedback.referenced_paths(path.read_bytes()):
                    candidate = root / ref
                    if candidate.is_file() and candidate.resolve().is_relative_to(root.resolve()):
                        paths_to_capture.append(candidate)
            except (KeyError, ValueError, TypeError, AttributeError):
                pass  # Invalid/missing/hash-mismatched references remain feedback evidence gaps.
        if (path.name.startswith('weekly_comparison') or (path.name == 'manifest.json' and root / 'output/research' in path.parents)
                or path.parent.name == 'shortline_comparisons'):
            try:
                value = json.loads(path.read_bytes())
                refs = [row.get('frozen_candidates_path') for row in value.get('rows', [])]
                if path.parent.name == 'shortline_comparisons':
                    refs += [item.get('path') for item in value.get('inputs', []) if isinstance(item, dict)]
                for row in value.get('rows', []):
                    for reference in (row.get('source_refs') or {}).values():
                        if isinstance(reference, dict):
                            refs.append(reference.get('path'))
                refs += list(value.get('artifacts', {}).values())
                for ref in refs:
                    if isinstance(ref, str) and ref.startswith('output/research/'):
                        candidate = root / ref
                        if candidate.is_file() and candidate.resolve().is_relative_to(root.resolve()):
                            paths_to_capture.append(candidate)
            except (ValueError, TypeError, AttributeError):
                pass  # Main capture records the malformed artifact below.
    for path in sorted(set(paths_to_capture)):
        relative = path.relative_to(root).as_posix()
        if relative in contents:
            continue
        # Symlinks must not silently import evidence from another workspace.
        if not path.resolve().is_relative_to(root.resolve()):
            files.append(dict(path=relative, status='invalid', error='outside_root'))
            continue
        data = path.read_bytes()
        contents[relative] = data
        files.append(_snapshot_bytes(relative, data, snapshot_dir))
    manifest = dict(schema_version=1, eod_feedback_contract=1, files=files, missing_patterns=missing,
                    source_semantics='captured bytes; mtime is never an observation time')
    manifest['sha256'] = _hash(_canonical(manifest))
    return manifest, contents


def verify_snapshots(report: dict) -> list[str]:
    manifest = report.get('input_manifest', {})
    errors = []
    unsigned = {key: value for key, value in manifest.items() if key != 'sha256'}
    if manifest.get('sha256') != _hash(_canonical(unsigned)):
        errors.append('input_manifest_checksum_mismatch')
    if report.get('as_of', '') >= weekly_insights.START:
        result = report.get('mode_cash_review')
        if not isinstance(result, dict) or _hash(_canonical(result)) != manifest.get('mode_cash_review_sha256'):
            errors.append('mode_cash_review_mismatch')
    saved_manifest = report.get('snapshot_manifest_path')
    if not saved_manifest or not Path(saved_manifest).is_file():
        errors.append('snapshot_manifest_missing')
    elif Path(saved_manifest).read_bytes() != _canonical(manifest):
        errors.append('snapshot_manifest_checksum_mismatch')
    for item in manifest.get('files', []):
        path = item.get('snapshot_path')
        if not path:
            errors.append(f"snapshot_missing:{item['path']}")
        elif not Path(path).is_file() or _hash(Path(path).read_bytes()) != item.get('sha256'):
            errors.append(f"snapshot_checksum_mismatch:{item['path']}")
    return errors


def _load(contents: dict[str, bytes], path: str) -> list[dict]:
    try:
        return _rows(contents[path], path)
    except (KeyError, ValueError, UnicodeError):
        return []


def _fill_audit(contents: dict[str, bytes], as_of: dt.date) -> dict:
    entries: dict[tuple, list[dict]] = defaultdict(list)
    invalid = 0
    for source in ('output/live/positions.jsonl', 'output/live/paper_trades.jsonl'):
        for row in _load(contents, source):
            if source.endswith('paper_trades.jsonl') and row.get('side') != 'BUY':
                continue
            day = _date(row.get('entry_date') or row.get('date'))
            if not day or row.get('book') not in ('A', 'B', 'T'):
                invalid += 1
                continue
            if day > as_of.isoformat():
                continue
            key = (row['book'], row.get('code'), day,
                   _number(row.get('shares')), _number(row.get('entry_price') or row.get('price')))
            if key[1] is None or key[3] is None or key[4] is None:
                invalid += 1
                continue
            entries[key].append(row)
    windows = {}
    for weeks in (1, 4, 12):
        start = (as_of - dt.timedelta(weeks=weeks) + dt.timedelta(days=1)).isoformat()
        counts, books = Counter(), defaultdict(Counter)
        for key, rows in entries.items():
            if key[2] < start:
                continue
            classes = {_fill_class(row) for row in rows}
            # Missing duplicate metadata does not erase known provenance; conflicting
            # concrete metadata cannot upgrade an estimate to a window label.
            category = ('fallback' if 'fallback' in classes else 'proxy' if 'proxy' in classes
                        else 'reported_window' if 'reported_window' in classes else 'unknown')
            counts[category] += 1
            books[key[0]][category] += 1
        total = sum(counts.values())
        windows[f'{weeks}w'] = dict(start=start, end=as_of.isoformat(), entry_count=total,
            fallback_count=counts['fallback'], proxy_count=counts['fallback']+counts['proxy'],
            unknown_count=counts['unknown'], reported_window_count=counts['reported_window'],
            confirmed_window_count=0,
            fallback_proportion=counts['fallback']/total if total else None,
            proxy_proportion=(counts['fallback']+counts['proxy'])/total if total else None,
            excluded_from_confirmed_count=total,
            by_book={book: dict(value) for book, value in sorted(books.items())})
    return dict(windows=windows, invalid_identity_count=invalid,
        count_semantics='unique book/code/entry_date/shares/price entries; positions and BUY duplicates merged',
        limitations=['reported_window is a saved label without original window/hash/clock verification',
                     'all legacy labels remain excluded from executable confirmation; comparison originals are verified separately',
                     'paper audit is not a no-KOL counterfactual or an alpha estimate'])


def _comparison_source_errors(row: dict, freeze: dict, contents: dict[str, bytes], *, as_of: dt.date) -> list[str]:
    """Verify separate persisted facts, never trust the comparison's summaries.

    These explicit research-export schemas are only understood for local paper
    simulation. Native production receipts have no such adapter here; absence of
    an adapter is insufficient evidence, never inferred broker confirmation.
    """
    errors, sources = [], {}
    refs = row.get('source_refs')
    if not isinstance(refs, dict):
        refs = {}
    for kind in ('decision', 'execution', 'market', 'fees'):
        ref = refs.get(kind)
        raw = contents.get(ref.get('path')) if isinstance(ref, dict) and isinstance(ref.get('path'), str) else None
        if raw is None or _hash(raw) != ref.get('sha256'):
            errors.append(f'{kind}_original_missing_or_checksum_mismatch')
            continue
        try:
            source = json.loads(raw)
            if not isinstance(source, dict) or source.get('schema_version') != f'weekly-{kind}-facts.v1':
                errors.append(f'{kind}_source_schema_not_adapted')
                continue
            sources[kind] = source
            observed = _proof_time(source['observed_at'])
            expected_clock = row.get('selection_as_of') if kind == 'decision' else row.get('outcome_as_of')
            if observed != _proof_time(expected_clock) or observed.astimezone(ZoneInfo('Asia/Shanghai')).date() > as_of:
                errors.append(f'{kind}_source_observation_clock_unproven')
            for field in ('sample_id', 'option', 'code', 'book', 'runtime', 'day'):
                if source.get(field) != row.get(field) or source.get(field) in (None, ''):
                    errors.append(f'{kind}_source_identity_mismatch')
        except (ValueError, UnicodeError, KeyError, TypeError):
            errors.append(f'{kind}_original_invalid')
    if len({ref['path'] for ref in refs.values()
            if isinstance(ref, dict) and isinstance(ref.get('path'), str)}) < 4:
        errors.append('independent_fact_originals_required')
    if len(sources) != 4:
        return errors
    if row.get('runtime') != 'paper':
        return errors + ['native_broker_source_schema_not_adapted']
    decision, execution, market, fees = (sources[kind] for kind in ('decision', 'execution', 'market', 'fees'))
    try:
        if row.get('code') not in {candidate.get('code') for candidate in freeze.get('candidates', [])}:
            errors.append('decision_code_not_in_frozen_candidates')
        if (decision.get('frozen_candidates_sha256') != row.get('frozen_candidates_sha256')
                or execution.get('decision_sha256') != refs['decision']['sha256']
                or execution.get('market_sha256') != refs['market']['sha256']
                or fees.get('execution_sha256') != refs['execution']['sha256']):
            errors.append('source_fact_chain_checksum_mismatch')
        selected = _proof_time(decision['selected_at'])
        requested = _proof_time(decision['requested_at'])
        entry, exit_fill = execution['entry'], execution['exit']
        entry_clock, exit_clock = _proof_time(entry['filled_at']), _proof_time(exit_fill['filled_at'])
        if (selected != _proof_time(row['selection_as_of']) or requested > selected
                or not selected <= _proof_time(entry['submitted_at']) <= entry_clock < exit_clock
                or exit_clock != _proof_time(row['outcome_as_of'])
                or _date(entry['filled_at']) != row['day']
                or _date(exit_fill['filled_at']) != row['outcome_date']
                or _date(exit_fill['filled_at']) > as_of.isoformat()
                or _date(entry['filled_at']) >= _date(exit_fill['filled_at'])):
            errors.append('source_decision_fill_chronology_unproven')
        if decision.get('net_cash_flow') != 0 or _number(decision.get('capital_base')) != _number(row.get('capital_base')):
            errors.append('source_budget_or_cashflow_mismatch')
        prices, quantities = [], []
        for leg, fill in (('entry', entry), ('exit', exit_fill)):
            quote = market[leg]
            price, shares = _number(fill['price']), _number(fill['shares'])
            if price is None or price <= 0 or shares is None or shares <= 0 or int(shares) != shares:
                errors.append('source_price_or_quantity_invalid')
                return errors
            if (fill.get('side') != ('BUY' if leg == 'entry' else 'SELL') or fill.get('status') != 'filled'
                    or fill.get('code') != row['code'] or quote.get('code') != row['code']
                    or quote.get('source') != 'xiaocao_proprietary' or quote.get('trade_status') != 'trading'
                    or _number(quote.get('volume')) is None or _number(quote['volume']) <= 0
                    or _proof_time(quote['observed_at']) != _proof_time(fill['filled_at'])
                    or _proof_time(fill['observed_at']) < _proof_time(fill['filled_at'])
                    or _proof_time(fill['observed_at']).astimezone(ZoneInfo('Asia/Shanghai')).date() > as_of):
                errors.append('source_fill_market_identity_or_clock_unproven')
            if leg == 'entry':
                if int(shares) % 100 or _number(decision.get('shares')) != shares:
                    errors.append('source_buy_lot_or_decision_quantity_mismatch')
                basis = fill.get('fill_basis')
                if basis not in WINDOW_BASES or basis != row.get('fill_basis') or fill.get('fill_fallback'):
                    errors.append('source_proxy_or_unknown_fill')
                low, high, vwap = (_number(quote.get(field)) for field in ('low', 'high', 'vwap'))
                limit = _number(decision.get('limit_price'))
                if None in (low, high, vwap, limit) or not 0 < low <= vwap <= high or low > limit:
                    errors.append('source_opening_window_or_limit_unproven')
                else:
                    expected = min(vwap, limit) if basis.endswith('capped_by_limit') else vwap
                    if abs(price-expected) > 1e-9 or price > limit:
                        errors.append('source_paper_fill_price_mismatch')
            elif fill.get('fill_basis') != 'paper_exit_proprietary_quote' or _number(quote.get('trade')) != price:
                errors.append('source_exit_quote_or_fill_unproven')
            prices.append(price)
            quantities.append(shares)
        if quantities[0] != quantities[1]:
            errors.append('source_roundtrip_quantity_mismatch')
        entry_gross, exit_gross = prices[0]*quantities[0], prices[1]*quantities[1]
        entry_fee, exit_fee = _number(fees.get('entry_fee')), _number(fees.get('exit_fee'))
        if fees.get('fee_basis') != 'paper_model_rate' or None in (entry_fee, exit_fee) or min(entry_fee, exit_fee) < 0:
            return errors + ['source_fee_amount_or_basis_unproven']
        for leg, gross, fee in (('entry', entry_gross, entry_fee), ('exit', exit_gross, exit_fee)):
            rate = _number(fees.get(leg+'_fee_rate'))
            if rate is None or rate < 0 or abs(gross*rate-fee) > 0.011:
                errors.append('source_fee_rate_amount_mismatch')
        capital = _number(decision.get('capital_base'))
        if capital is None or capital <= 0:
            return errors + ['source_capital_base_unproven']
        actual = dict(gross_ret=(exit_gross-entry_gross)/entry_gross,
                      cost_ret=(entry_fee+exit_fee)/entry_gross,
                      net_ret=(exit_gross-entry_gross-entry_fee-exit_fee)/entry_gross,
                      exposure=entry_gross/capital, turnover=(entry_gross+exit_gross)/(2*capital),
                      decision_latency_seconds=(selected-requested).total_seconds(),
                      execution_latency_seconds=(entry_clock-_proof_time(entry['submitted_at'])).total_seconds())
        for field, value in actual.items():
            recorded = _number(row.get(field))
            if recorded is None or abs(recorded-value) > 1e-9:
                errors.append(f'{field}_does_not_match_source_facts')
    except (KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError):
        errors.append('source_fact_economics_or_clocks_incomplete')
    return errors


def _comparison(data: dict, *, as_of: dt.date, evidence: dict, contents: dict[str, bytes]) -> dict:
    errors = []
    rows = data.get('rows', [])
    expected = data.get('expected_sample_ids', [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        rows = []
        errors.append('invalid_rows')
    if not isinstance(expected, list) or not expected or len(set(map(str, expected))) != len(expected):
        expected = []
        errors.append('expected_sample_inventory_missing_or_duplicate')
    if data.get('return_unit') != 'fraction':
        errors.append('explicit_fraction_units_required')
    n_tried = _number(data.get('n_tried'))
    if n_tried is None or n_tried < 2 or int(n_tried) != n_tried:
        errors.append('honest_multiple_comparison_count_required')
    indexed = {}
    reference = {}
    future_rows = 0
    train_end, test_start = _date(data.get('train_end')), _date(data.get('test_start'))
    if not train_end or not test_start or train_end >= test_start:
        errors.append('chronological_oos_split_missing')
    for original in rows:
        row = dict(original)
        numeric_fields = ('capital_base', 'net_cash_flow', 'exposure', 'turnover', 'gross_ret', 'cost_ret',
                          'net_ret', 'decision_latency_seconds', 'execution_latency_seconds')
        for field in numeric_fields:
            if _number(row.get(field)) is not None:
                row[field] = _number(row[field])
        day = _date(row.get('day'))
        if not day:
            errors.append('signal_date_missing')
            continue
        outcome_day = _date(row.get('outcome_date'))
        if day > as_of.isoformat() or not outcome_day or outcome_day > as_of.isoformat():
            future_rows += 1
            errors.append('future_or_unmatured_rows')
            continue
        option, sample = row.get('option'), str(row.get('sample_id'))
        if option not in OPTIONS or sample not in set(map(str, expected)):
            errors.append('unexpected_option_or_sample')
            continue
        key = (sample, option)
        if key in indexed:
            errors.append('duplicate_option_sample')
        indexed[key] = row
        try:
            selection = _proof_time(row.get('selection_as_of'))
            outcome = _proof_time(row.get('outcome_as_of'))
            declaration = _proof_time(data.get('split_declared_at'))
            if selection.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat() != day:
                errors.append('selection_after_signal_day')
            if selection >= outcome or declaration >= selection:
                errors.append('selection_or_split_contaminated_by_outcome')
            if outcome.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat() != outcome_day:
                errors.append('outcome_clock_date_mismatch')
        except (ValueError, TypeError):
            errors.append('point_in_time_clocks_missing')
        digest = row.get('frozen_candidates_sha256')
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            errors.append('frozen_candidate_checksum_missing')
        freeze_path = row.get('frozen_candidates_path')
        freeze_data = contents.get(freeze_path) if isinstance(freeze_path, str) else None
        freeze = {}
        if freeze_data is None or _hash(freeze_data) != digest:
            errors.append('frozen_candidate_original_missing_or_checksum_mismatch')
        else:
            try:
                freeze = json.loads(freeze_data)
                if (freeze.get('day') != day or str(freeze.get('sample_id')) != sample
                        or _proof_time(freeze.get('captured_at')) > _proof_time(row.get('selection_as_of'))):
                    errors.append('frozen_candidate_identity_or_chronology_mismatch')
                if not isinstance(freeze.get('candidates'), list) or not freeze['candidates']:
                    errors.append('frozen_candidate_inventory_missing')
                # A freeze made from labels is selection contamination even if its
                # top-level clock claims to predate the outcome.
                forbidden = {'strat_ret', 'base_ret', 'net_ret', 'executable_net_ret',
                             'net_realized_ret', 'outcome_date', 'outcome_as_of'}
                if any(not isinstance(candidate, dict) or forbidden.intersection(candidate)
                       for candidate in freeze.get('candidates', [])):
                    errors.append('outcome_fields_in_selection_freeze')
            except (ValueError, TypeError, AttributeError):
                errors.append('invalid_frozen_candidate_original')
        errors.extend(_comparison_source_errors(row, freeze, contents, as_of=as_of))
        for field in ('capital_base', 'net_cash_flow', 'exposure', 'turnover', 'gross_ret', 'cost_ret',
                      'net_ret', 'decision_latency_seconds', 'execution_latency_seconds'):
            if _number(row.get(field)) is None:
                errors.append(f'{field}_missing_or_nonfinite')
        if _number(row.get('capital_base')) is not None and float(row['capital_base']) <= 0:
            errors.append('invalid_capital_base')
        if row.get('runtime') not in ('paper', 'live') or row.get('book') != 'B':
            errors.append('book_runtime_identity_missing')
        if _fill_class(row) != 'reported_window' and row.get('fill_basis') != 'broker_confirmed':
            errors.append('proxy_or_unknown_fill')
        if row.get('runtime') == 'live' and row.get('fill_basis') != 'broker_confirmed':
            errors.append('app_cannot_consume_paper_fill')
        if row.get('runtime') == 'paper' and row.get('fill_basis') == 'broker_confirmed':
            errors.append('paper_cannot_consume_app_fill')
        if row.get('return_basis') != 'per_trade_net' or row.get('net_cash_flow') != 0:
            errors.append('cashflow_adjusted_paired_trade_basis_required')
        if all(_number(row.get(field)) is not None for field in ('gross_ret', 'cost_ret', 'net_ret')):
            if row['cost_ret'] < 0 or abs(row['gross_ret']-row['cost_ret']-row['net_ret']) > 1e-9:
                errors.append('cost_net_identity_mismatch')
        if any(row.get(field) is not None and _number(row[field]) is not None and row[field] < 0
               for field in ('exposure', 'turnover', 'decision_latency_seconds', 'execution_latency_seconds')):
            errors.append('negative_exposure_turnover_or_latency')
        facts = (day, outcome_day, digest, row.get('capital_base'), row.get('book'), row.get('runtime'))
        if sample in reference and reference[sample] != facts:
            errors.append('paired_frozen_cohort_or_budget_mismatch')
        reference[sample] = facts
    for sample in expected:
        if any((str(sample), option) not in indexed for option in OPTIONS):
            errors.append('incomplete_three_option_coverage')
    errors = sorted(set(errors))
    options = []
    for option in OPTIONS:
        selected = [indexed[(str(s), option)] for s in expected if (str(s), option) in indexed]
        result = dict(option=option, n_samples=len(selected), conclusion='insufficient_evidence',
                      mean_net_ret=None, mean_cost_ret=None, evidence=evidence)
        if not errors and selected:
            values = [row['net_ret'] for row in selected]
            train = [row for row in selected if row['day'] <= train_end]
            test = [row for row in selected if row['day'] >= test_start]
            if len(train)+len(test) != len(selected):
                errors.append('rows_outside_train_test_split')
            result.update(mean_net_ret=sum(values)/len(values), worst_net_ret=min(values),
                mean_cost_ret=sum(row['cost_ret'] for row in selected)/len(selected),
                mean_exposure=sum(row['exposure'] for row in selected)/len(selected),
                mean_turnover=sum(row['turnover'] for row in selected)/len(selected),
                net_cash_flow=sum(row['net_cash_flow'] for row in selected),
                mean_decision_latency_seconds=sum(row['decision_latency_seconds'] for row in selected)/len(selected),
                mean_execution_latency_seconds=sum(row['execution_latency_seconds'] for row in selected)/len(selected),
                train_samples=len(train), test_samples=len(test))
            if option != OPTIONS[0]:
                paired = [dict(day=row['day'], strat_ret=row['net_ret'],
                    base_ret=indexed[(str(row['sample_id']), OPTIONS[0])]['net_ret']) for row in selected]
                # Guard's split is chronological half of independent days. The saved
                # design must match it rather than silently moving its OOS boundary.
                days = sorted({row['day'] for row in selected})
                if days[:len(days)//2] != sorted({row['day'] for row in train}):
                    errors.append('declared_split_does_not_match_guard')
                result['guard_result'] = guards.evaluate_hypothesis(paired, n_tried=int(n_tried), cache_only=True)
                result['conclusion'] = ('supported' if result['guard_result']['verdict'] == 'PASS'
                    else 'insufficient_evidence' if result['guard_result']['n_days'] < 8 else 'rejected')
            else:
                result['conclusion'] = 'baseline_observed'
        options.append(result)
    if errors:
        for result in options:
            result.update(conclusion='insufficient_evidence', mean_net_ret=None)
    return dict(comparison_id=data.get('comparison_id'), evidence=evidence,
                conclusion='insufficient_evidence' if errors else 'evaluated', options=options,
                missing_evidence=sorted(set(errors)), future_rows_excluded=future_rows,
                semantics='per-trade net fractional returns; no compounded portfolio return or causal certification')


def _research_runs(contents: dict[str, bytes], *, as_of: dt.date) -> list[dict]:
    results = []
    for path in sorted(p for p in contents if p.endswith('/manifest.json') and not p.startswith('output/live/auto/runs/')):
        manifests = _load(contents, path)
        if not manifests:
            results.append(dict(path=path, conclusion='insufficient_evidence', missing_evidence=['invalid_manifest']))
            continue
        manifest = manifests[0]
        observed = _date(manifest.get('created_at'))
        if observed and observed > as_of.isoformat():
            continue
        errors = []
        artifact_paths = {}
        for kind, default in (('trades', 'trades.jsonl'), ('verdict', 'verdict.json')):
            named = manifest.get('artifacts', {}).get(kind, default)
            # Resolve existing recorded root-relative refs, otherwise the copied
            # artifact beside its immutable run manifest; never follow external paths.
            candidate = str(named)
            artifact_paths[kind] = candidate if candidate in contents else str(Path(path).parent / Path(candidate).name)
            if artifact_paths[kind] not in contents:
                errors.append(f'{kind}_artifact_missing')
        trades = _load(contents, artifact_paths['trades'])
        expected_hash = manifest.get('inputs', {}).get('trades_sha256')
        if expected_hash != _hash(contents.get(artifact_paths['trades'], b'')):
            errors.append('trades_checksum_mismatch')
        if manifest.get('inputs', {}).get('n_rows') != len(trades):
            errors.append('trade_count_mismatch')
        if not observed:
            errors.append('run_observation_date_missing')
        if not manifest.get('protocol_id'):
            errors.append('protocol_missing')
        params = manifest.get('parameters', {})
        if params.get('cache_only') is not True:
            errors.append('cache_only_proof_missing')
        if any(not _date(row.get('day')) or row['day'] > as_of.isoformat() for row in trades):
            errors.append('future_or_undated_trades')
        # Old run artifacts retain their recorded verdict, but returns-only rows
        # cannot certify costs, selection chronology, fills or portfolio cash flows.
        if not manifest.get('evidence', {}).get('comparison_path'):
            errors.append('paired_cost_fill_chronology_comparison_missing')
        verdicts = _load(contents, artifact_paths['verdict'])
        recorded = manifest.get('verdict', {}).get('status')
        actual = verdicts[0].get('verdict') if verdicts else None
        if actual != recorded:
            errors.append('recorded_verdict_mismatch')
        results.append(dict(path=path, sha256=_hash(contents[path]), hypothesis_id=manifest.get('hypothesis_id'),
            observed_date=observed, recorded_verdict=recorded, conclusion='insufficient_evidence',
            n_rows=len(trades), n_days=len({r.get('day') for r in trades}),
            parameters=params, diagnostics=manifest.get('diagnostics', {}),
            recorded_metrics=verdicts[0] if verdicts else {}, missing_evidence=errors,
            scope='recorded_run_not_a_new_research_verdict'))
    return results


def observe_pause_and_hold(contents: dict[str, bytes], as_of: dt.date) -> dict:
    """Read the two research accounts from the same frozen weekly input manifest."""
    cutoff = as_of.isoformat()
    if cutoff < "2026-11-30":
        return {"status": "before_first_session"}
    closed = _load(contents, f"output/research/entry_clock_forward/closed_sessions/{cutoff}.json")
    last = closed[0].get("last_open", cutoff) if closed and closed[0].get("day") == cutoff else cutoff
    prefix = RISK_REVIEWS.removesuffix("*.json")
    reports = {Path(p).stem: p for p in contents if p.startswith(prefix) and Path(p).stem <= last}
    if last not in reports:
        return {"status": "gap", "as_of": cutoff, "missing_summary_for": last}
    missing = []
    latest = None
    for day in sorted(reports):
        rows = _load(contents, reports[day])
        row = rows[0] if len(rows) == 1 else {}
        hashes = row.get("source_hashes")
        sessions = row.get("exchange_sessions")
        if (row.get("as_of") != day or row.get("authority") != 0 or row.get("schema_version") != 1
                or not isinstance(hashes, dict) or not isinstance(sessions, list) or not sessions
                or not all(isinstance(d, str) and _date(d) == d for d in sessions)
                or sessions != sorted(set(sessions)) or sessions[-1] != day
                or not isinstance(row.get("studies"), dict)):
            missing.append(reports[day])
            continue
        carry_reg = _load(contents, CARRY_OBSERVATIONS + 'registration.json')
        anchor = carry_reg[0].get('source_sha256', '') if carry_reg else ''
        required = {CARRY_OBSERVATIONS + 'registration.json', CARRY_OBSERVATIONS + f'anchors/{anchor}.json',
                    HOLD_OBSERVATIONS + 'closing/2026-11-27.json', PAUSE_OBSERVATIONS + 'registration.json', PAUSE_OBSERVATIONS + f'days/{day}.json',
                    HOLD_OBSERVATIONS + 'registration.json', HOLD_OBSERVATIONS + f'closing/{day}.json',
                    HOLD_OBSERVATIONS + f'calendar/{day}.json'}
        for session in sessions:
            required.update((CARRY_OBSERVATIONS + f'days/{session}.json',
                             PAUSE_OBSERVATIONS + f'days/{session}.json',
                             HOLD_OBSERVATIONS + f'calendar/{session}.json',
                             HOLD_OBSERVATIONS + f'closing/{session}.json',
                             HOLD_OBSERVATIONS + f'quotes/{session}/0930.json',
                             HOLD_OBSERVATIONS + f'quotes/{session}/0945.json'))
        if day == last:
            required.update(p for p in contents if any(Path(p).match(pattern) for pattern in RISK_SOURCE_PATTERNS)
                            and all(not _date(part) or _date(part) <= last for part in Path(p).parts))
        missing.extend(sorted(required - hashes.keys()))
        missing.extend(p for p, digest in hashes.items() if p not in contents or _hash(contents[p]) != digest)
        if row.get("errors") or not {"app_hold", "paper_pause", "historical_carry"} <= (row.get("studies") or {}).keys():
            missing.append(reports[day])
        if day == last:
            latest = row
            missing.extend(prefix + d + '.json' for d in sessions if d not in reports)
    return {"status": "gap" if missing or latest is None else "captured",
            "as_of": last, "source_gaps": sorted(set(missing)), "studies": (latest or {}).get("studies", {}),
            "source": reports[last], "authority": 0}


def build_weekly_evidence(root: Path, *, as_of: dt.date, snapshot_dir: Path | None = None,
                          prepare_mode_cash_runs: bool = False) -> dict:
    from xiaocao.research.shortline_comparison import observe_shortline_research
    manifest, contents = _capture(root, snapshot_dir, as_of)
    reserve = paper_reserve_coverage.weekly(contents, as_of)
    follow_up = {}
    if as_of.isoformat() >= weekly_insights.START:
        registration_path = 'docs/research/2026-11-30-mode-cash.json'
        registration = _load(contents, registration_path)
        trial = registration[0] if len(registration) == 1 else {}
        registered_day = _date(trial.get('registered_at'))
        follow_up['mode_cash_review'] = weekly_mode_cash.weekly(contents, as_of, reserve,
                                                               registered_day=registered_day)
        if prepare_mode_cash_runs and registered_day:
            from xiaocao.research import mode_cash_guard_runs
            try:
                runs = mode_cash_guard_runs.prepare(root, as_of, follow_up['mode_cash_review'], trial)
                for path, raw in runs.items():
                    if path in contents and contents[path] != raw:
                        raise ValueError(f"formal run changed during the weekly freeze: {path}")
                for path, raw in runs.items():
                    if path not in contents:
                        manifest['files'].append(_snapshot_bytes(path, raw, snapshot_dir))
                        contents[path] = raw
                if runs:
                    manifest['files'].sort(key=lambda item: item['path'])
                    manifest['missing_patterns'] = [p for p in manifest['missing_patterns'] if p not in runs]
            except (OSError, ValueError, KeyError) as exc:
                follow_up['mode_cash_review']['guard_publication_gap'] = str(exc)
        follow_up['strategy_insight_inventory'] = weekly_insights.inventory(contents, as_of.isoformat())
        # Keep the source-derived balances immutable while the owner adds judgments to the plan.
        manifest['mode_cash_review_sha256'] = _hash(_canonical(follow_up['mode_cash_review']))
        manifest['sha256'] = _hash(_canonical({k: v for k, v in manifest.items() if k != 'sha256'}))
    manifest_path = None
    if snapshot_dir is not None:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = snapshot_dir / (manifest['sha256'] + '.manifest.json')
        manifest_bytes = _canonical(manifest)
        try:
            with manifest_path.open('xb') as stream:
                stream.write(manifest_bytes)
        except FileExistsError:
            if manifest_path.read_bytes() != manifest_bytes:
                raise ValueError('immutable input manifest corrupted')
    refs = {item['path']: {key: item[key] for key in ('path', 'sha256') if key in item}
            for item in manifest['files']}
    comparisons = []
    for path in sorted(p for p in contents if Path(p).name.startswith('weekly_comparison') and p.endswith('.json')):
        rows = _load(contents, path)
        comparisons.append(_comparison(rows[0] if rows else {}, as_of=as_of, evidence=refs[path], contents=contents))
    hypotheses = {}
    for row in _load(contents, 'kronos_screen/HYPOTHESES.jsonl'):
        observed = _date(row.get('ts'))
        if not observed or observed > as_of.isoformat() or not row.get('id'):
            continue
        # Ledger is append-only but sort by real observation time for as-of truth.
        if row['id'] not in hypotheses or row['ts'] > hypotheses[row['id']]['observed_at']:
            hypotheses[row['id']] = dict(hypothesis_id=row['id'], claim=row.get('claim'),
                observed_at=row['ts'], recorded_verdict=row.get('verdict'), metrics=row.get('metrics', {}),
                rejected_by=row.get('rejected_by', []), conclusion='insufficient_evidence',
                evidence=refs['kronos_screen/HYPOTHESES.jsonl'],
                scope='historical_verdict_not_this_week', missing_evidence=['immutable_run_and_full_attribution_required'])
    runs = _research_runs(contents, as_of=as_of)
    empty_options = [dict(option=option, conclusion='insufficient_evidence', mean_net_ret=None,
                          missing_evidence=['saved_three_option_paired_comparison_missing']) for option in OPTIONS]
    missing = [item['path'] for item in manifest['files'] if item['status'] == 'invalid']
    if not comparisons:
        missing.append('saved_three_option_paired_comparison_missing')
    missing.extend(error for comparison in comparisons for error in comparison['missing_evidence'])
    proposals = []
    for identity, objective, falsifier, evidence in (
        ('paired-options', '冻结同一候选、预算与 OOS 分割，比较无 KOL / 有界 KOL / 挑战者',
         '费用后改善不能在 OOS 保留，或只由单周/单赢家/缩仓解释',
         ['expected_sample_ids', 'frozen_candidates_sha256', 'selection/outcome clocks', 'three-option net costs']),
        ('proxy-fill', '量化缺分钟窗口及实时重试代理对纸面结论的敏感度',
         '剔除代理后样本不足或优势消失，则不能称为已确认可执行改善',
         ['saved fill basis/fallback', 'same-cohort confirmed-window sensitivity', 'missing-window counts']),
        ('cashflow-time', '分账户验证资金划拨、费用与延迟对收益的影响',
         '无法闭合净投入/净值/费用或缺自然运行时刻，则不认定收益或速度提升',
         ['dated accounting statements', 'capital flow chain', 'source/decision/order/fill timestamps']),
    ):
        proposals.append(dict(experiment_id=f'weekly-evidence-{as_of.isoformat()}-{identity}', objective=objective,
            falsifier=falsifier, required_evidence=evidence, status='proposed_not_run', owner='weekly research owner',
            next_review=(as_of+dt.timedelta(days=7)).isoformat(),
            rollback='retain current strategy; remove only isolated research experiment artifacts',
            auto_apply_eligible=False))
    accounting = []
    for path in sorted(p for p in contents if '/accounting_reports/' in p):
        values = _load(contents, path)
        value = values[0] if values else {}
        # The native statement export nests its dated mark under valuation;
        # filename/hash and the export's current wall clock are not mark dates.
        valuation = value.get('valuation') if isinstance(value.get('valuation'), dict) else value
        observed_at = valuation.get('observed_at') or valuation.get('as_of')
        day = _date(observed_at or valuation.get('trade_date') or valuation.get('date'))
        if not day:
            missing.append(f'accounting_report_undated:{path}')
            continue
        if day > as_of.isoformat():
            continue
        accounting.append(dict(evidence=refs[path], report=value, valuation=valuation,
            observed_at=observed_at, valuation_status=value.get('valuation_status', 'not_recorded'),
            profit_attribution='not_established',
            missing_evidence=['full dated settlement/capital-flow chain and actual-fee verification required']))
    return dict(schema_version=1, as_of=as_of.isoformat(), authority='research_observer_only',
        status='evaluated' if comparisons and not missing else 'insufficient_evidence',
        input_manifest=manifest, snapshot_manifest_path=str(manifest_path.resolve()) if manifest_path else None,
        hypotheses=list(hypotheses.values()), research_runs=runs,
        option_comparison=dict(options=empty_options if not comparisons else [], comparisons=comparisons),
        paper_fill_audit=_fill_audit(contents, as_of), accounting_observations=accounting,
        production_observations=build_production_observations(contents, as_of=as_of),
        entry_cycle_review=observe_entry_cycle(contents, as_of),
        breakout_rank_coverage=breakout_coverage.weekly(contents, as_of, _forward_current),
        pause_and_hold_review=observe_pause_and_hold(contents, as_of),
        paper_reserve_coverage=reserve, **follow_up,
        day_limit_pair=observe_day_pair(contents, as_of),
        shortline_research=observe_shortline_research(contents, as_of=as_of),
        app_b_forward=observe_app_b_forward(contents, as_of=as_of),
        eod_feedback=eod_feedback.observe_feedback(contents, as_of=as_of),
        missing_evidence=sorted(set(missing)), exploration_proposals=proposals,
        promotion=dict(auto_promote=False, writes_verdict_ledger=False, changes_strategy=False),
        limitations=['saved observations are not independent broker/source verification',
                     'A/B identical-entry exit difference is descriptive exit evidence, never KOL selection alpha',
                     'overlapping 1/4/12-week windows are not independent OOS samples',
                     'cash movements are not profit; absent accounting and actual fees remain unknown'])


_FORWARD_ECONOMIC_CHECKS = {
    "net_yuan": "累计相对净差", "ex_best_yuan": "去掉最好机会日后的净差",
    "train_yuan": "前半段净差", "test_yuan": "后半段净差",
    "challenger_net_yuan": "试验臂绝对净利",
}


def _render_matched_cashflows(comparisons: dict, period: str) -> list[str]:
    lines = []
    for name, row in comparisons.items():
        if "control_net_yuan" not in row:
            continue  # Older frozen studies have only the paired-difference headline.
        conditional = row.get("conditional_model", {})
        if conditional.get("dates"):
            lines.append(f"  {period} {name} 有 {len(conditional['dates'])} 个条件估算机会，"
                         f"模型两臂净利 {conditional['challenger_net_yuan']:+.2f}／"
                         f"{conditional['control_net_yuan']:+.2f} 元，条件净差 {conditional['net_yuan']:+.2f} 元，"
                         f"首个资金路径缺口 {row.get('first_unpriced_cashflow') or '退出日待证'}。")
        if row["net_yuan"] is None:
            lines.append(f"  {period} {name} 尚无可确认的已结配对。")
            continue
        share = row["best_share_of_positive_differences_pct"]
        concentration = f"最大单日占全部正净差的 {share:.1f}%" if share is not None else "尚无正净差日"
        ex_best = row["ex_best_yuan"]
        remainder = f"{ex_best:+.2f} 元" if ex_best is not None else "不足两日"
        lines.append(f"  {period} {name} 已确认 {row['opportunity_days']} 日，试验臂／对照臂已结净利 {row['challenger_net_yuan']:+.2f}／"
                     f"{row['control_net_yuan']:+.2f} 元。相对净差 {row['net_yuan']:+.2f} 元，"
                     f"其中正收益部分差额 {row['positive_profit_difference_yuan']:+.2f} 元，"
                     f"亏损减少额 {row['losses_avoided_yuan']:+.2f} 元。"
                     f"配对持平 {row['confirmed_tie_days']} 日，最好日 {row['best_relative_day']} 贡献 "
                     f"{row['best_day_difference_yuan']:+.2f} 元，{concentration}，去最好日后 {remainder}。")
    return lines


def render_weekly_evidence(report: dict, *, include_exploration_proposals: bool = True) -> list[str]:
    if not report:
        return ['- 缺少冻结研究证据；收益、成本与样本外结论未知。']
    labels = {'supported': '支持（限定已保存样本）', 'rejected': '拒绝',
              'insufficient_evidence': '证据不足', 'baseline_observed': '基线观测'}
    lines = ['## 数据证据与方案比较', '',
             f"- 输入清单 sha256=`{report['input_manifest']['sha256']}`；捕获 {len(report['input_manifest']['files'])} 个文件；缺失模式 {len(report['input_manifest']['missing_patterns'])} 项。",
             '- 结论只约束已保存样本，不自动升级策略；配对 A/B 出场差不解释为 KOL 选股 alpha。', '',
             '| 比较 / 方案 | 结论 | 样本 | 净收益均值 | 成本均值 | OOS | 判断/执行秒 |',
             '|---|---|---:|---:|---:|---|---|']
    groups = report['option_comparison']['comparisons']
    for group in groups or [dict(comparison_id='未提供', options=report['option_comparison']['options'])]:
        for option in group['options']:
            pct = lambda value: 'N/A' if value is None else f'{value*100:.3f}%'
            wf = option.get('guard_result', {}).get('walk_forward', {})
            oos = f"train={wf['train_edge']:.6f}, test={wf['test_edge']:.6f}" if wf else 'N/A'
            latency = f"{option.get('mean_decision_latency_seconds', 'N/A')}/{option.get('mean_execution_latency_seconds', 'N/A')}"
            lines.append(f"| {group['comparison_id']} / {option['option']} | {labels[option['conclusion']]} | {option.get('n_samples', 'N/A')} | {pct(option.get('mean_net_ret'))} | {pct(option.get('mean_cost_ret'))} | {oos} | {latency} |")
        if group.get('missing_evidence'):
            lines.append('- 对照缺口：'+'；'.join(group['missing_evidence']))
    lines += ['', '### 已记录假设与研究运行', '']
    if not report['hypotheses'] and not report['research_runs']:
        lines.append('- 未提供可读的假设裁决或研究运行。')
    for row in report['hypotheses']:
        metrics = row['metrics']
        lines.append(f"- `{row['hypothesis_id']}`：历史记录 {row['recorded_verdict']}（{row['observed_at']}）；本次复核 {labels[row['conclusion']]}；n_days={metrics.get('n_days', 'N/A')}，train/test={metrics.get('train_edge', 'N/A')}/{metrics.get('test_edge', 'N/A')}。")
    for row in report['research_runs']:
        lines.append(f"- 研究 `{row['path']}`：记录 {row.get('recorded_verdict', 'N/A')}，本次 {labels[row['conclusion']]}；缺口：{'；'.join(row['missing_evidence']) or '尚未完成独立归因复核'}。")
    lines += ['', '### 纸面成交证据与资金口径', '']
    for window, audit in report['paper_fill_audit']['windows'].items():
        proportion = audit['fallback_proportion']
        fraction = 'N/A' if proportion is None else f'{proportion:.1%}'
        reported = audit.get('reported_window_count', audit.get('confirmed_window_count', 0))
        lines.append(f"- {window}：独立入场 {audit['entry_count']}，记录窗口标签 {reported}（原窗口待证），fallback {audit['fallback_count']}（{fraction}），全部代理 {audit['proxy_count']}，未知 {audit['unknown_count']}；本表标签均不进入可执行确认，对照实验原件另行验证。")
    lines.append(f"- APP 已保存会计观测 {len(report['accounting_observations'])} 份；资金划拨不计利润，缺完整净值/现金流/实际费用时不计算账户收益。")
    for observation in report['accounting_observations']:
        value = observation['valuation']
        lines.append(f"- 会计观测 {observation['observed_at']}：净投入 {value.get('net_contributed_capital', 'N/A')}，标记净值 {value.get('marked_nav', 'N/A')}，累计盈亏 {value.get('cumulative_pnl') if value.get('cumulative_pnl') is not None else 'N/A'}，已实现/浮动 {value.get('realized_pnl', 'N/A')}/{value.get('unrealized_pnl', 'N/A')}；费用 {value.get('fee_basis', 'unknown')}，状态 {value.get('status', 'unknown')}（已保存观测，未认证收益）。")
    lines += ['', *render_production_observations(report.get('production_observations') or {})]
    day_pair = report.get("day_limit_pair") or {}
    if day_pair.get("status") == "observed":
        lines.append(f"APP 同限价 DAY 影子截至 {day_pair['day']}，已观察 {day_pair['opportunities']} 次，"
                     f"截至周末覆盖 {day_pair['current']}，09:46 减 09:31 的净值差（元）{day_pair['difference_yuan']}，"
                     f"两组尚未平仓 {day_pair['open_lots']}，缺失交易日 {day_pair['historical_gaps']}。")
        walk = day_pair.get("relay_walkdown") or {}
        lines.append(f"09:45 榜首封板顺延，相对等额现金的参考净值差 {walk.get('net_yuan')} 元，"
                     f"自然观测缺口 {walk.get('gaps')}；APP 小仓回撤观测 {day_pair.get('split_risk')}。")
        for session, trial in day_pair.get("split_trials", {}).items():
            actual = trial["actual"]
            lines.append(f"- {session} APP 09:46 子单 {trial['child_id']}，状态 {actual['status']}，"
                         f"买入/卖出 {actual.get('bought')}/{actual.get('sold')} 股，同量入场节省（估费/实费）"
                         f"{trial['estimated_entry_saving_yuan']} / {trial['entry_saving_yuan']} 元，"
                         f"实际退出相对 09:31 影子的已结净差 {trial['net_difference_yuan']} 元。")
    elif day_pair.get("status") in ("invalid", "registered"):
        lines.append(f"APP 同限价 DAY 影子状态 {day_pair['status']}，{day_pair.get('reason', '等待首次自然收盘')}。")
    lines.extend(paper_reserve_coverage.render(report.get("paper_reserve_coverage")))
    if "mode_cash_review" in report:
        lines.extend(weekly_mode_cash.render(report["mode_cash_review"]))
    lines.extend(breakout_coverage.render(report.get("breakout_rank_coverage")))
    risk_review = report.get("pause_and_hold_review", {})
    if risk_review.get("status") in ("captured", "gap"):
        lines += ["", "### Paper 暂停与 APP 尾盘强持的同资金观察", "",
                  f"截止 {risk_review['as_of']}，取证状态 {risk_review['status']}。"
                  f"当周冻结来源：{risk_review.get('source', '缺当日研究回执')}。"
                  "分组账本、手续费和逐日缺口见计划 pause_and_hold_review。跨权益日的股息、送转与配股另待核实。"]
        studies = risk_review.get("studies", {})
        for cost, arm in studies.get("paper_pause", {}).get("arms", {}).items():
            count = arm["closed_cohort_days"]
            net = f"{arm['closed_cohort_net_cents']/100:+.2f} 元" if count else "待结算"
            lines.append(f"- Paper 暂停期 {cost}：已平仓且证据完整的买入日 {count} 个，"
                         f"相对现金净差 {net}，未平 {len(arm['open_lots'])} 笔。")
        for name, arm in studies.get("historical_carry", {}).get("arms", {}).items():
            net = arm.get("net_vs_cash_cents")
            settled = f"{net/100:+.2f} 元" if net is not None else "待完整结算"
            lines.append(f"- 11 月历史余仓 {name}，状态 {arm['state']}，相对现金 {settled}。")
        for family, group in studies.get("app_hold", {}).get("families", {}).items():
            for reason, row in group.get("by_reason", {}).items():
                lines.append(f"- APP {family}／{reason}：可配对 {row['matched']} 笔，未平 {row['open']} 笔，"
                             f"隔夜相对尾盘的逐决策净卖款差（元），"
                             f"常规 {row['normal_delta_yuan'] if row['matched'] else '待结'}、"
                             f"压力 {row['stress_delta_yuan'] if row['matched'] else '待结'}。")
    cycle = report.get('entry_cycle_review') or {}
    if cycle.get("status") == "observed":
        lines += ["", "### 盘中买点与低位接力的同资金对照", "",
                  f"冻结资料截至 {cycle['as_of']}，本周截止日覆盖 {cycle['through_review_date']}。"]
        for name, study in cycle["studies"].items():
            cumulative = {k: v["net_yuan"] for k, v in study["cumulative"].items()}
            recent = {k: v["net_yuan"] for k, v in study["recent_20"].items() if k.startswith("stress/")}
            lines.append(f"- {name} 成熟 {study['matured']} 日，累计各对照扣成本净差（元）{cumulative}，"
                         f"最近最多 20 次压力成本净差 {recent}，压力回撤 {study['funded_stress_drawdown_pct']:.2f}%。")
            lines.extend(_render_matched_cashflows(study["cumulative"], "累计"))
            if "open_funded_entry_dates" in study:
                lines.append(f"  待结资金对应买入日 {len(study['open_funded_entry_dates'])} 个，"
                             f"相关观测窗口有缺口 {len(study['source_gap_dates'])} 日。")
            lines.append(f"  本周处置 {study['weekly_action']}，当前风险项 {study['current_blockers']}。")
            if study.get("frequency_check_due"):
                lines.append("  请追查机会稀少的环节及行情覆盖，记录继续或终止的依据。")
            if study.get("fixed_decision"):
                lines.append(f"  首 40 次结论 {study['fixed_decision']['decision']}，"
                             f"此后已结清 {study['subsequent_days']} 次。")
                for comp, failures in study.get("fixed_economic_shortfalls", {}).items():
                    labels = "、".join(_FORWARD_ECONOMIC_CHECKS[k] for k in failures)
                    lines.append(f"  首 40 次 {comp} 的 {labels} 未达到原先的正收益要求。")
            followup = study.get("post_decision_review")
            if followup:
                action = ("先核对资金风险、缺口与待结持仓"
                          if followup["stage"] == "reconcile_sources" or not cycle["through_review_date"]
                          else "进入人工研究复核")
                lines.append(f"  首轮裁决后首批 20 个已结算机会日从 {followup['dates'][0]} 到 "
                             f"{followup['dates'][-1]}，{action}。此项只供研究复核，不产生 APP 资格。")
                lines.extend(_render_matched_cashflows(followup["comparisons"], "后续首 20 次"))
    elif cycle.get("status") == "registered_no_natural_report":
        lines.append(f"盘中资金对照登记于 {cycle['activated_at']}，尚无自然收盘报告，周复盘应核对首次窗口。")
    elif cycle.get("status") == "invalid":
        lines.append(f"盘中资金对照原件校验失败：{cycle['reason']}。")
    shortline = report.get('shortline_research') or {}
    if shortline.get('status') == 'observed':
        lines += ['', '### 短线统一流程的前向证据', '',
                  f"- 已保存原冻结选择记录 {shortline['selection_days']} 日；选择记录不代表独立资金组合已运行。"]
        for item in shortline['comparisons']:
            pair = item['paired_exit']
            value = pair['mean_b_minus_a_pp']
            mean_pp = 'N/A' if value is None else f'{value:+.4f}pp'
            lines.append(f"- 截至 {item['end']}：严格同进场退出 {pair['eligible_pairs']} 对，B−A 均值 {mean_pp}；仅描述该样本，不自动晋级。证据 `{item['evidence']['path']}`。")
    if shortline.get('invalid'):
        lines.append(f"- 短线研究文件校验失败 {len(shortline['invalid'])} 份，未作为比较结论。")
    if not shortline.get('current_window_report_observed'):
        lines.append('- 本次窗口的短线比较尚未证明完成；旧报告保留原日期，不作为本周新结论。')
    if include_exploration_proposals:
        lines += ['', '### 下一步探索（提案，未运行）', '']
        for proposal in report['exploration_proposals']:
            lines.append(f"- `{proposal['experiment_id']}`：{proposal['objective']}；证伪：{proposal['falsifier']}；负责人 {proposal['owner']}；复核 {proposal['next_review']}；回滚 {proposal['rollback']}。")
    forward=report.get("app_b_forward",{})
    if forward.get("status")=="observed_model_accounts":
        lines.extend(["", "### APP B 独立资金对照（模型成交）", "",
                      "| 账户 | 费用后模型收益 | 未决模型订单 | 估值时间 |", "|---|---:|---:|---|"])
        for variant,account in forward["accounts"].items():
            value=account.get("net_model_return_pct")
            shown="未知" if value is None else f"{value:+.3f}%"
            unresolved = account.get("pending_orders",0) + account["unknown_orders"]
            lines.append(f"| {variant} | {shown} | {unresolved} | {account['valuation_observed_at']} |")
        labels = {"source":"原始来源", "rules":"规则版本", "policy_and_selection":"政策或选股",
                  "account_allocation":"资金分配", "execution_model":"执行模型", "final_order_economics":"订单数量或限价"}
        for row in forward.get("app_plan_comparisons", []):
            reason = (labels.get(row.get("first_divergence"),"计划经济字段一致，成交未证明一致")
                      if row["status"] == "compared" else "APP 最终计划缺证")
            lines.append(f"- {row['trade_date']} APP 与资金对照：{reason}。")
        if forward.get("missing_morning_dates"):
            lines.append("缺少原 morning 观察日：" + "、".join(forward["missing_morning_dates"]))
        coverage = forward.get("calendar_coverage", {})
        if coverage.get("status") not in {"covered_through_report_date", "not_started"}:
            lines.append(f"日历覆盖仅证明至 {coverage.get('observed_through') or '未知'}；至本次报告日期 {coverage.get('report_date')} 的尾段未证明，不能视作无缺日。")
        missing_eod = sorted({day for account in forward["accounts"].values() for day in account.get("missing_eod_dates", [])})
        if missing_eod:
            lines.append("缺少 EOD 估值日：" + "、".join(missing_eod))
        lines.append("模型成交和盘后时序单独标注；缺证与完整日期分母保留，晋级仍需研究门和人工决策。")
    return lines


def _forward_current(contents, last_day, as_of):
    prefix = "output/research/entry_clock_forward/"
    eligible = True
    session = dt.date.fromisoformat(last_day) + dt.timedelta(days=1)
    while session <= as_of:
        if session.weekday() < 5:
            day = session.isoformat()
            raw = contents.get(prefix + "closed_sessions/" + day + ".json")
            proof = json.loads(raw) if raw else {}
            rows = proof.get("closed_rows") or []
            if (proof.get("day") != day or proof.get("exchange") != "SSE"
                    or proof.get("last_open") != last_day or not rows
                    or not all(str(r.get("calDate") or r.get("tradeDate")).replace("-", "") == day.replace("-", "")
                               and str(r.get("isOpen")).lower() in ("0", "false") for r in rows)):
                eligible = False
                break
        session += dt.timedelta(days=1)
    return eligible


def observe_day_pair(contents, as_of):
    reg = contents.get(DAY_PAIR + "registration.json")
    if not reg:
        return {"status": "not_observed"}
    try:
        registration = json.loads(reg)
        start = _proof_time(registration["registered_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        if start > as_of.isoformat():
            return {"status": "not_observed"}
        if registration["protocol"]["id"] != "app-day-limit-pair-v1":
            raise ValueError("day_pair_protocol")
        previous = None
        count = 0
        last = None
        for path in sorted(p for p in contents if p.startswith(DAY_PAIR) and p.endswith(".close.json")):
            day = Path(path).name.removesuffix(".close.json")
            if not start <= day <= as_of.isoformat():
                continue
            last = json.loads(contents[path])
            if last["day"] != day or last["protocol"] != "app-day-limit-pair-v1" or last["prior_sha256"] != previous or last["registration_sha256"] != _hash(reg) or last["receipt_sha256"] != _hash(_canonical({k:v for k,v in last.items() if k!="receipt_sha256"})):
                raise ValueError("day_pair_chain")
            morning = last.get("morning") or {}
            if morning.get("status")!="gap" or morning.get("receipt_sha256"):
                stamp=_proof_time(morning["observed_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
                if (contents.get(DAY_PAIR+day+".morning.json") != _canonical(morning)
                        or morning["receipt_sha256"]!=_hash(_canonical({k:v for k,v in morning.items() if k!="receipt_sha256"}))
                        or morning["day"]!=day or morning["registration_sha256"]!=_hash(reg)
                        or morning["status"]!="gap" and (stamp.date().isoformat()!=day or stamp.strftime("%H%M")!="0930")):
                    raise ValueError("missing_original_day_pair_seal")
            entry = (last.get("relay_walkdown") or {}).get("entry_receipt") or {}
            if entry.get("status")!="gap" and "relay_walkdown" in last:
                decision = entry["decision"]
                raw_rank = contents["output/research/entry_clock_forward/pool_observations/"+day+"/0932.json"]
                if (contents.get(DAY_PAIR+day+".relay-entry.json")!=_canonical(entry)
                        or contents.get(DAY_PAIR+day+".relay-decision.json")!=_canonical(decision)
                        or _hash(raw_rank)!=decision["rank_sha256"]):
                    raise ValueError("relay_forward_sources_mismatch")
            previous = _hash(contents[path])
            count += last["effects"]["0931/normal"]["entry"]["status"] in ("model_buy", "expired_unfilled", "insufficient_cash")
        if not last:
            return {"status":"registered" if _forward_current(contents,start,as_of) else "invalid",
                    "registered_at":registration["registered_at"],"source_sha256":_hash(reg),
                    "reason":"no_natural_close_through_review_date"}
        current = _forward_current(contents, last["day"], as_of)
        diff = {}
        for cost in ("normal","stress"):
            a,b = (last["net_yuan"][t + "/" + cost] for t in ("0946","0931"))
            diff[cost] = round(a-b,2) if a is not None and b is not None and current and not last["historical_gaps"] else None
        from .split_evidence import verify
        trials={}
        for day,v in last.get("split_trials",{}).items():
            try:
                source=v["source_sha256"]
                raw=contents[DAY_PAIR+"split_evidence/"+source+".json"]
                if _hash(raw)!=source:raise ValueError("split_source_changed")
                packet = json.loads(raw)
                verify(packet,v["actual"],day)
                if packet["assignment"]["sha256"] != v["assignment"]:
                    raise ValueError("split_assignment_mismatch")
                trials[day]={k:v[k] for k in ("child_id","actual","entry_saving_yuan","estimated_entry_saving_yuan","net_difference_yuan")}
                trials[day]["assignment"] = v["assignment"]
                trials[day]["exit_gaps"] = v.get("exit_gaps", {})
                trials[day]["shadow_entries"] = {}
                for cost in ("normal", "stress"):
                    entry = v["entries"].get(cost) or {}
                    trials[day]["shadow_entries"][cost] = entry.get("status") or "missing"
                    if entry.get("status") not in {"model_buy", "expired_unfilled", "insufficient_cash"}:
                        if (v["entry_saving_yuan"].get(cost) is not None or v["net_difference_yuan"].get(cost) is not None):
                            raise ValueError("split_shadow_gap_with_outcome")
                        continue
                    actual=v["actual"]
                    fee=actual.get("buy_actual_fee")
                    saving=round(entry["basis"]/100-actual["buy_gross"]-fee,2) if (entry["status"]=="model_buy"
                        and actual.get("bought")==entry["shares"] and fee is not None) else None
                    pnl=0 if actual["status"]=="no_submit" else actual.get("actual_realized_net")
                    account=v["arms"][cost]
                    diff_net=round(pnl-account["realized"]/100,2) if (pnl is not None
                        and not account["lots"] and entry["status"]!="gap"
                        and not v.get("exit_gaps", {}).get(cost)) else None
                    if saving!=v["entry_saving_yuan"][cost] or diff_net!=v["net_difference_yuan"][cost]:raise ValueError("split_difference_mismatch")
            except (KeyError,ValueError,TypeError) as exc:
                trials[day]=dict(child_id=v.get("child_id"),assignment=v.get("assignment"),actual={"status":"gap","reason":str(exc)},
                                 entry_saving_yuan=None,estimated_entry_saving_yuan=None,net_difference_yuan=None)
        walk=last.get("relay_walkdown") or {}
        return {"status":"observed", "day":last["day"], "source_sha256":previous,
                "opportunities":count,"current":current,"historical_gaps":last["historical_gaps"],"difference_yuan":diff,
                "open_lots":{k:len(v["lots"]) for k,v in last["accounts"].items()},
                "relay_walkdown":{"dated_partial_net":walk.get("net_yuan"),"gaps":walk.get("gaps"),
                                 "net_yuan":walk.get("net_yuan") if current and not walk.get("gaps") else None},
                "split_risk":last.get("split_risk"),
                "split_trials":trials}
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        return {"status":"invalid","reason":str(exc)}


def _split_review_gaps(trial):
    actual = trial["actual"]
    gaps = []
    status = actual["status"]
    if status == "closed":
        if actual.get("bought", 0) and any(actual.get(k) is None for k in
                                           ("buy_actual_fee", "sell_actual_fee", "actual_realized_net")):
            gaps.append("settled_quantity_actual_fees_or_net_missing")
    elif status != "no_submit":
        gaps.append(status + ":" + str(actual.get("reason") or "actual_order_or_lot_unsettled"))
    for cost in ("normal", "stress"):
        entry = (trial.get("shadow_entries") or {}).get(cost)
        if entry not in {"model_buy", "expired_unfilled", "insufficient_cash"}:
            gaps.append(f"0931/{cost}:{entry or 'missing'}")
        elif (trial.get("net_difference_yuan") or {}).get(cost) is None:
            gaps.append(f"0931/{cost}:paired_net_unsettled")
    return gaps


def _split_weekly_inventory(contents, view, as_of):
    from xiaocao.live.entry_clock_pilot import AUTH, parse_assignment
    split = view.get("split_trials", {})
    rights = SPLIT_PILOT + "authorization.json"
    gaps = {}
    try:
        authorization = json.loads(contents[rights])
        if (authorization["scope"] != AUTH
                or _proof_time(authorization["enabled_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date() > as_of):
            raise ValueError("authorization_scope_or_time")
    except (ValueError, KeyError, TypeError) as exc:
        gaps["authorization"] = [str(exc)]
    dated = {}
    verified = []
    for path, raw in contents.items():
        if not path.startswith(SPLIT_PILOT + "assignments/"):
            continue
        day = Path(path).stem
        if day > as_of.isoformat():
            continue
        dated[day] = _hash(raw)
        try:
            doc, _, _ = parse_assignment(raw, day)
            stamp = _proof_time(doc["sealed_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
            if stamp.date().isoformat() != day or stamp.strftime("%H%M") >= "0931":
                raise ValueError("assignment_original_invalid")
            verified.append(day)
            if doc["sha256"] != split.get(day, {}).get("assignment"):
                raise ValueError("assignment_missing_from_close_or_mismatched")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            gaps[day] = [str(exc)]
    for day, trial in split.items():
        reasons = _split_review_gaps(trial)
        if day not in dated:
            reasons.append("assignment_original_missing")
        if reasons:
            gaps.setdefault(day, []).extend(reasons)
    risk = view.get("split_risk")
    risk = risk if isinstance(risk, dict) else {}
    drawdown = risk.get("max_drawdown_yuan")
    known_drawdown = type(drawdown) in (int, float) and math.isfinite(drawdown) and drawdown >= 0
    marked = all(type(risk.get(k)) in (int, float) and math.isfinite(risk[k])
                 for k in ("peak_yuan", "nav_yuan"))
    if view["status"] == "observed" and (not known_drawdown or type(risk.get("paused")) is not bool
                                         or risk.get("budget_yuan") != AUTH["drawdown_budget_yuan"] or not marked):
        gaps["risk"] = ["invalid_or_missing_frozen_risk"]
    pause = contents.get(SPLIT_PILOT + "pause")
    stop = (pause is not None or risk.get("paused") is True or max(len(dated), len(split)) >= AUTH["maximum_assignments"]
            or known_drawdown and drawdown >= AUTH["drawdown_budget_yuan"])
    return {"assignment_files": dated, "verified_assignment_days": sorted(verified), "coverage_gaps": gaps,
            "pause_marker_sha256": _hash(pause) if pause is not None else None, "stop": stop}


def day_pair_follow_up(plan):
    """Rebuild required weekly responses from the saved evidence, before any writes."""
    as_of = dt.date.fromisoformat(plan["date"])
    if as_of < DAY_PAIR_REGISTERED:
        return None
    evidence = plan.get("data_evidence_review", {})
    manifest = evidence.get("input_manifest", {})
    if not manifest.get("sha256") or evidence.get("as_of") != plan["date"]:
        raise ValueError("weekly day-pair requires its dated frozen inventory")
    prefix = "output/research/entry_clock_forward/"
    contents = {item["path"]: Path(item["snapshot_path"]).read_bytes()
                for item in manifest["files"] if item.get("snapshot_path")
                and item["path"].startswith((DAY_PAIR, SPLIT_PILOT, prefix + "closed_sessions/", prefix + "pool_observations/"))}
    view = observe_day_pair(contents, as_of)
    if evidence.get("day_limit_pair") != view:
        raise ValueError("weekly day-pair observation differs from frozen originals")
    # The manifest binds omissions and corrupt or missing receipts as well as positive observations.
    digest = view.get("source_sha256") if view["status"] in {"observed", "registered"} else manifest["sha256"]
    split = view.get("split_trials", {})
    inventory = _split_weekly_inventory(contents, view, as_of)
    stale = view["status"] not in {"registered", "observed"} or view.get("current") is False
    replies = plan.get("entry_cycle_responses") or {}
    responses = {}
    for name in DAY_PAIR_STUDIES:
        allowed = {"continue_shadow", "reconcile_evidence", "retire"}
        if name == "app_split":
            allowed.add("hold_pilot")
            gap = view.get("historical_gaps") or inventory["coverage_gaps"]
        else:
            walk = view.get("relay_walkdown") or {}
            gap = walk.get("gaps") or view["status"] == "observed" and not walk.get("net_yuan")
        if stale or gap:
            allowed.discard("continue_shadow")
        if name == "app_split" and inventory["stop"]:
            allowed = {"hold_pilot", "retire"}
        item = replies.get(name) or {}
        if (item.get("disposition") not in allowed or item.get("source_sha256") != digest
                or not all(isinstance(item.get(k), str) and item[k].strip()
                           for k in ("reason", "owner", "next_review"))):
            raise ValueError(f"weekly {name} requires {sorted(allowed)}, reason, owner, next_review and source_sha256={digest}")
        if dt.date.fromisoformat(item["next_review"]) <= as_of:
            raise ValueError(f"weekly {name} requires a future next_review date")
        responses[name] = item
    return {"status": view["status"], "through": view.get("day"), "current": view.get("current"),
            "source_sha256": digest, "historical_gaps": view.get("historical_gaps"),
            "input_manifest_sha256": manifest["sha256"], "split_inventory": inventory,
            "walkdown_gaps": (view.get("relay_walkdown") or {}).get("gaps"), "split_risk": view.get("split_risk"),
            "observed_assignments": (len(inventory["verified_assignment_days"])
                                     if len(inventory["verified_assignment_days"]) == len(inventory["assignment_files"])
                                     and (inventory["assignment_files"] or view["status"] == "observed"
                                          and not inventory["coverage_gaps"]) else None),
            "assignments_in_close": len(split) if view["status"] == "observed" else None,
            "responses": responses}


def observe_entry_cycle(contents, as_of):
    """Read the latest eligible frozen report and bind each account to its bytes."""
    prefix = "output/research/entry_clock_forward/"
    paths = sorted(p for p in contents if Path(p).match(FORWARD_REVIEWS)
                   and Path(p).stem <= as_of.isoformat())
    if not paths:
        raw = contents.get(prefix + "registration.json")
        if raw:
            try:
                reg = json.loads(raw)
                if _proof_time(reg["activated_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date() <= as_of and reg["protocol"]["id"]=="relay-cycle-forward-v1":
                    return {"status":"registered_no_natural_report","activated_at":reg["activated_at"],"sha256":_hash(raw)}
            except (ValueError, KeyError, TypeError):
                return {"status":"invalid","reason":"invalid_registration"}
        return {"status": "not_observed"}
    path = paths[-1]
    try:
        report = json.loads(contents[path])
        if report["as_of"] != Path(path).stem or set(report["studies"]) != {"selected","cold","relay"}:
            raise ValueError("forward_review_identity")
        registration = json.loads(contents[prefix + "registration.json"])
        if _hash(_canonical(registration["protocol"])) != report["protocol_sha256"]:
            raise ValueError("forward_registration_mismatch")
        # A weekend has no scheduled exchange session. Each intervening weekday
        # needs its own explicit exchange closure and the latest open-session date.
        eligible = _forward_current(contents, report["as_of"], as_of)
        for name, study in report["studies"].items():
            fixed = study.get("fixed_decision")
            if fixed:
                if _canonical(fixed) != contents[prefix + "milestones/" + name + "-40.json"] or fixed["study"] != name:
                    raise ValueError("forward_milestone_mismatch")
            elif study["stage"] == "app_pilot_review_due":
                raise ValueError("missing_forward_milestone")
            study["weekly_action"] = study["stage"] if eligible else "reconcile_missing_current_session"
        for src in [report, *(s["fixed_decision"] for s in report["studies"].values() if "fixed_decision" in s)]:
            hashes = src["source_hashes"]
            if set(hashes) != {"clock","cycle"}:
                raise ValueError("forward_inputs_missing")
            for key, digest in hashes.items():
                raw = contents[prefix + "evidence/" + digest + ".json"]
                if _hash(raw) != digest:
                    raise ValueError("forward_inputs_mismatch")
                obj = json.loads(raw)
                if any(d > src["as_of"] for d in obj["days"]):
                    raise ValueError("forward_future_inputs")
                if key == "cycle" and (obj["protocol"] != registration["protocol"]
                                        or obj["activated_at"] != registration["activated_at"]):
                    raise ValueError("forward_account_registration")
            for manifest in src.get("manifests", {}).values():
                base = "output/research/runs/" + Path(manifest["path"]).parent.name + "/"
                doc = json.loads(contents[base + "manifest.json"])
                trades = contents[base + "trades.jsonl"]
                verdict = json.loads(contents[base + "verdict.json"])
                if (_hash(contents[base + "manifest.json"]) != manifest["sha256"]
                        or _hash(trades) != doc["inputs"]["trades_sha256"]
                        or doc["verdict"]["status"] != verdict["verdict"]
                        or manifest["status"] != verdict["verdict"]
                        or [json.loads(row)["day"] for row in trades.splitlines()] != src["dates"]):
                    raise ValueError("forward_guard_manifest_mismatch")
        return {"status":"observed","as_of":report["as_of"],"through_review_date":eligible,
                "studies":report["studies"],"path":path,"sha256":_hash(contents[path]),
                "cycle_dispositions":report["cycle_dispositions"], "cycle_gaps":report["cycle_gaps"]}
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        return {"status":"invalid","path":path,"reason":str(exc)}


def observe_app_b_forward(contents: dict, *, as_of: dt.date | dt.datetime) -> dict:
    path = "output/research/app_b_forward/performance.json"
    raw = contents.get(path)
    if raw is None:
        return {"status":"not_observed","authority":0}
    try:
        # The weekly entrypoint is an inclusive China calendar-date observer;
        # callers with a timestamp retain their exact, aware evidence cutoff.
        cutoff = (as_of if isinstance(as_of, dt.datetime) else
                  dt.datetime.combine(as_of, dt.time.max, ZoneInfo("Asia/Shanghai")))
        cutoff = _proof_time(cutoff.isoformat()).astimezone(ZoneInfo("Asia/Shanghai"))
        value = json.loads(raw)
        if (value.get("schema_version")!="app-b-forward-performance.v1" or value.get("authority")!=0
                or _proof_time(value["as_of"])>cutoff):
            raise ValueError("forward report unproved")
        coverage = dict(value.get("calendar_coverage") or {"status":"unproved_tail", "observed_through":None})
        report_date = cutoff.date().isoformat()
        coverage["report_date"] = report_date
        # Successful and missing mornings partition the report's known calendar
        # dates. Re-evaluate their EOD obligation at the consumer's cutoff, even
        # when a same-day refresh failed. No weekday/calendar inference is used.
        known_dates = set(value["consumed_morning_days"]) | set(value.get("missing_morning_dates", []))
        expected_eod = {day for day in known_dates
                        if day < report_date or (day == report_date and cutoff.hour >= 15)}
        for account in value["accounts"].values():
            account["missing_eod_dates"] = sorted(set(account.get("missing_eod_dates", [])) |
                                                 (expected_eod - set(account.get("eod_curve", {}))))
            if account["missing_eod_dates"]:
                account["drawdown_coverage"] = "incomplete"
        if coverage.get("status") != "not_started" and (not coverage.get("observed_through") or coverage["observed_through"] < report_date):
            coverage.update(status="unproved_tail", report_date=report_date,
                            unproved_tail={"after":coverage.get("observed_through"),"through":report_date})
            for account in value["accounts"].values():
                account["drawdown_coverage"] = "unproved_calendar_tail"
        return {"status":"observed_model_accounts","authority":0,"source_sha256":_hash(raw),
                "source_path":path,"source_reported_at":value["as_of"],"accounts":value["accounts"],
                "calendar_coverage":coverage,
                "app_plan_comparisons":value.get("app_plan_comparisons",[]),
                "missing_morning_dates":value.get("missing_morning_dates",[]),
                "consumed_morning_days":value["consumed_morning_days"],"promotion":"PROPOSAL_ONLY"}
    except (ValueError,KeyError,TypeError):
        return {"status":"unproved","authority":0}
