"""APP/Paper cache-only readers do not depend on the mutable-cache writer lock."""
import fcntl
from datetime import timedelta

import pytest

from tests.test_kol_trading_context import publication, register, Reader, Clock, build
from xiaocao.kol import trading_context as tc


def test_cache_only_consumers_can_read_while_cache_lock_is_owned_without_mutating_cache(tmp_path):
    items = [publication('reader-fixture')]
    register(tmp_path, items)
    reader, clock = Reader(items), Clock()
    build(tmp_path, reader, clock)
    baseline = build(tmp_path, reader, clock, read_report_ids=[], include_report_bodies=False)
    directory = tmp_path/tc.CACHE_RELATIVE_PATH
    cache_before = {p:p.read_bytes() for p in directory.glob('*.cache.json')}
    calls = len(reader.calls)
    with (directory/'.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshots = [build(tmp_path, reader, clock, read_report_ids=[], include_report_bodies=False)
                     for _ in ('app', 'paper')]
        # A real refresh must still respect the original single cache writer.
        with pytest.raises(tc.TradingContextError, match='context_cache_busy'):
            build(tmp_path, reader, clock, refresh=True)
    assert len(reader.calls) == calls
    assert all(s['coverage']['registered_longitudinal_complete'] for s in snapshots)
    assert all(s['viewpoints'] == baseline['viewpoints'] for s in snapshots)
    assert {p:p.read_bytes() for p in directory.glob('*.cache.json')} == cache_before


def test_cache_only_reader_does_not_repair_bad_cache_or_claim_it_complete(tmp_path):
    items = [publication('reader-fixture')]
    register(tmp_path, items)
    reader, clock = Reader(items), Clock()
    build(tmp_path, reader, clock)
    path = next((tmp_path/tc.CACHE_RELATIVE_PATH).glob('*.cache.json'))
    path.write_text('{"corrupt":true}')
    original = path.read_bytes()
    calls = len(reader.calls)
    value = build(tmp_path, reader, clock, read_report_ids=[])
    assert value['coverage']['registered_longitudinal_complete'] is False
    assert any(i['code']=='cache_invalid_rebuild_required' for i in value['coverage']['incomplete_reasons'])
    assert path.read_bytes() == original and len(reader.calls) == calls


def test_cache_only_reader_cannot_use_a_future_cache_observation(tmp_path):
    items = [publication('reader-fixture')]
    register(tmp_path, items)
    reader, clock = Reader(items), Clock()
    build(tmp_path, reader, clock)
    calls = len(reader.calls)
    clock.now -= timedelta(minutes=1)
    value = build(tmp_path, reader, clock, read_report_ids=[])
    assert value['coverage']['registered_longitudinal_complete'] is False
    assert len(reader.calls) == calls
