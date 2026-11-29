"""Shared local-clock windows and source-bound quotes for forward research."""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from live_monitor import _detail_observed_at, _detail_trade_date

CHINA = ZoneInfo("Asia/Shanghai")


def now():
    return datetime.now(CHINA)


def save(path, state):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as stream:
        json.dump(
            state, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def at(day, hhmm):
    return datetime.fromisoformat(f"{day}T{hhmm[:2]}:{hhmm[2:]}:00").replace(
        tzinfo=CHINA
    )


def wait_until(target, clock, sleep):
    while (seconds := (target - clock()).total_seconds()) > 0:
        sleep(min(15, seconds))


def bar(client, code, day, minute):
    raw = client.minute_line(code, trade_date=day.replace("-", ""), count=241)
    hits = [
        r
        for r in raw
        if r.get("code") == code
        and str(r.get("tradeDate")) == day.replace("-", "")
        and str(r.get("tradeTime")).zfill(4) == minute
    ]
    if len(hits) != 1:
        return None
    return minute_point(hits[0])


def collect(client, codes, day, minute, deadline, clock, sleep):
    pending = list(dict.fromkeys(codes))
    points, errors = {}, {}
    while pending and clock() < deadline:
        for code in list(pending):
            if clock() >= deadline:
                break
            try:
                q = bar(client, code, day, minute)
            except Exception as exc:
                q = None
                errors[code] = type(exc).__name__
            observed = clock()
            if q and observed < deadline:
                points[code] = {**q, "observed_at": observed.isoformat()}
                pending.remove(code)
        if pending and clock() < deadline:
            sleep(min(2, (deadline - clock()).total_seconds()))
    return points, {
        code: errors.get(code, "exact_point_missing_or_late") for code in pending
    }


def _quote_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def minute_point(row):
    price = _quote_number(row.get("trade"))
    volume = _quote_number(row.get("vol"))
    if price is None or price <= 0 or volume is None or volume < 0 or not volume.is_integer():
        return None
    return {"trade": price, "vol": int(volume)}


def close_guard(client, code, day, *, include_bid_price=True):
    payload = client.second_line_detail_info(code)
    if isinstance(payload, dict) and code in payload:
        payload = {**payload[code], "code": payload[code].get("code", code)}
    rows = payload if isinstance(payload, list) else [payload]
    valid = []
    for r in rows:
        if not isinstance(r, dict) or r.get("code") != code:
            continue
        if _detail_trade_date(r) != day:
            continue
        timestamp = _detail_observed_at(r, day)
        if not timestamp or timestamp.astimezone(CHINA).date().isoformat() != day:
            continue
        minute = timestamp.astimezone(CHINA).strftime("%H%M")
        if not "1500" <= minute <= "1510":
            continue
        if not re.fullmatch(
            r"T[0-9]*|NORMAL|TRADING", str(r.get("tradeStatus") or "").upper()
        ):
            continue
        guard = {
            "down": _quote_number(r.get("downPrice")),
            "bid_shares": _quote_number(r.get("buyVol1")) if minute == "1500" else None,
            "quote_at": timestamp.isoformat(),
        }
        if include_bid_price:
            guard.update(code=code, upper=_quote_number(r.get("upPrice")),
                         bid_price=_quote_number(r.get("buyPrice1")) if minute == "1500" else None)
        valid.append(guard)
    return valid[0] if len(valid) == 1 else None
