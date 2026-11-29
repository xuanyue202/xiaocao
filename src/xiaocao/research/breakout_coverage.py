"""Read the original producer's breakout rankings from frozen weekly inputs."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.live.morning_bundle import SCHEMA, _decode_checkpoint, snapshot_rows
from xiaocao.strategy.mode_switch import _num, _truthy
from xiaocao.strategy.rules import RAW_QIBAO_BENCHMARK_MODE

START = dt.date(2026, 11, 30)
CALENDAR = "output/live/book_t_v2_trading_calendar.json"
CHINA = ZoneInfo("Asia/Shanghai")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def open_dates(calendar, as_of):
    dates = calendar.get("open_dates") if isinstance(calendar, dict) else None
    if (not isinstance(dates, list) or not dates or calendar.get("source") != "p-xcapi"
            or not all(isinstance(d, str) and len(d) == 10 for d in dates)):
        return []
    try:
        valid = all(dt.date.fromisoformat(d).isoformat() == d <= as_of.isoformat() for d in dates)
    except ValueError:
        return []
    return dates if valid and dates == sorted(set(dates)) and dates[-1] == calendar.get("as_of") else []


def _clock(value, day):
    clock = dt.datetime.fromisoformat(value)
    if clock.tzinfo is None or clock.astimezone(CHINA).date().isoformat() != day:
        raise ValueError("invalid producer time")
    return clock.astimezone(CHINA)


def _day(contents, day):
    commit_name = f"output/live/morning_bundle_commit_{day}.json"
    row = {"day": day, "status": "original_gap", "commit_path": commit_name}
    try:
        commit_raw = contents[commit_name]
        commit = json.loads(commit_raw)
        pointer = Path(commit["checkpoint_path"])
        relative = Path("output/live/morning_bundles") / day / pointer.parent.name / "checkpoint.json"
        if (commit.get("market_date") != day or commit.get("schema_version") != SCHEMA
                or ".." in pointer.parts or tuple(pointer.parts[-len(relative.parts):]) != relative.parts
                or (not pointer.is_absolute() and pointer != relative)):
            raise ValueError("commit_identity")
        raw = contents[str(relative)]
        if _digest(raw) != commit["checkpoint_sha256"]:
            raise ValueError("checkpoint_checksum")
        checkpoint = _decode_checkpoint(raw, day)
        binding = checkpoint["binding"]
        if pointer.parent.name != _digest(binding["strategy_run_id"].encode()):
            raise ValueError("checkpoint_run")
        snapshot = base64.b64decode(checkpoint["artifacts"]["snapshot"], validate=True)
        rows = snapshot_rows(snapshot, day)
        if any(r.get("book") != "B" or r.get("is_live") is not True or not isinstance(r.get("mode"), str)
               or not r["mode"] or not isinstance(r.get("code"), str) or not r["code"]
               or type(r.get("mode_exec_star")) is not bool for r in rows):
            raise ValueError("unexpected original universe")
        if not rows and checkpoint["capture"].get("source_readiness", {}).get("completeness") != "observed_responses":
            raise ValueError("unverified empty original")
        captured = _clock(checkpoint["capture"]["captured_at"], day)
        row.update(commit_sha256=_digest(commit_raw), checkpoint_sha256=commit["checkpoint_sha256"],
                   snapshot_sha256=binding["snapshot_raw_sha256"], captured_at=captured.isoformat(), rows=len(rows))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        return {**row, "reason": str(exc)}

    # Capture precedes publication. The ready receipt can be later, including on repair.
    try:
        ready = json.loads(contents[f"output/live/morning_bundle_ready_{day}.json"])
        published = _clock(ready["published_at"], day)
        if (ready.get("schema_version") != SCHEMA or ready.get("checkpoint_sha256") != row["checkpoint_sha256"]
                or any(ready.get(k) != v for k, v in binding.items()) or published < captured):
            raise ValueError("ready_binding")
        row.update(published_at=published.isoformat(), published_by_0931=published.time() <= dt.time(9, 31),
                   published_by_0946=published.time() <= dt.time(9, 46))
    except (KeyError, ValueError, TypeError, AttributeError):
        row.update(published_at=None, published_by_0931=None, published_by_0946=None)

    target = [r for r in rows if r.get("mode") == RAW_QIBAO_BENCHMARK_MODE]
    row.update(mode_candidates=len(target), producer_stars=[r["code"] for r in target if r.get("mode_exec_star") is True])
    if not target:
        return {**row, "status": "zero_mode_candidates", "neutral_order": []}

    eligible_rows = [r for r in rows if _truthy(r.get("mode_trade_eligible")) and not r["code"].endswith(".BJSE")]
    counts = (len(eligible_rows), sum(_num(r.get("k_score")) is not None for r in eligible_rows),
              sum(_num(r.get("p_score")) is not None for r in eligible_rows))
    ranked = {}
    for item in target:
        obs = item.get("breakout_rank_observation")
        if not isinstance(obs, dict) or not {"eligible_count", "k_count", "p_count", "within_mode_rank"} <= obs.keys():
            return {**row, "status": "rank_observation_gap"}
        values = tuple(obs[k] for k in ("eligible_count", "k_count", "p_count"))
        if not all(type(v) is int for v in values) or values != counts:
            return {**row, "status": "rank_observation_gap"}
        rank = obs["within_mode_rank"]
        eligible = _truthy(item.get("mode_trade_eligible")) and not item["code"].endswith(".BJSE")
        if rank is None and not eligible:
            continue
        if not eligible or type(rank) is not int or rank < 1 or rank in ranked:
            return {**row, "status": "rank_observation_gap"}
        ranked[rank] = item["code"]
    if (sorted(ranked) != list(range(1, len(ranked) + 1)) or len(set(ranked.values())) != len(ranked)
            or len(ranked) > counts[0]):
        return {**row, "status": "rank_observation_gap"}
    return {**row, "status": "observed" if ranked else "zero_mode_eligible",
            "eligible_count": counts[0], "k_count": counts[1], "p_count": counts[2],
            "neutral_order": [ranked[i] for i in sorted(ranked)]}


def weekly(contents, as_of, proved_closed):
    if as_of < START:
        return {"status": "before_first_session"}
    try:
        dates = open_dates(json.loads(contents[CALENDAR]), as_of)
    except (KeyError, ValueError, TypeError):
        dates = []
    days = []
    monday = as_of - dt.timedelta(days=as_of.weekday())
    for i in range(min(as_of.weekday() + 1, 5)):
        date = monday + dt.timedelta(days=i)
        day = date.isoformat()
        if dates and dates[0] <= day <= dates[-1] and day not in dates:
            continue
        calendar_proved = day in dates
        if dates and day > dates[-1]:
            try:
                if proved_closed(contents, dates[-1], date):
                    continue
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
        days.append({**_day(contents, day), "calendar_proved": calendar_proved})
    return {"status": "gap" if any(d["status"].endswith("gap") or not d["calendar_proved"]
                                  or d.get("published_at") is None for d in days) else "observed",
            "sessions": days, "authority": 0}


def render(data):
    if not data or "sessions" not in data:
        return []
    lines = ["", "### 标杆短线起爆晨间排序", ""]
    labels = {"observed": "已取得原始排序", "zero_mode_candidates": "冻结名单无本模式候选",
              "zero_mode_eligible": "本模式候选均未过门", "rank_observation_gap": "原始排序缺证",
              "original_gap": "晨间原件缺证"}
    for row in data["sessions"]:
        stars = "、".join(row.get("producer_stars", ["缺证"])) or "无"
        order = "、".join(row.get("neutral_order", ["缺证"])) or "无"
        lines.append(f"- {row['day']} {labels[row['status']]}，交易日历{'已核' if row['calendar_proved'] else '缺证'}，"
                     f"发布 {row.get('published_at') or '缺证'}，模式候选 {row.get('mode_candidates', '缺证')}，"
                     f"全组可比股票/K/P {row.get('eligible_count', '—')}/{row.get('k_count', '—')}/{row.get('p_count', '—')}，"
                     f"生产者原星 {stars}，中性顺位 {order}。")
    if not data["sessions"]:
        lines.append("本周截至复盘日没有已开市的交易日。")
    return lines
