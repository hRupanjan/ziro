"""Calendar windows, per-chat attribution and totals for F62."""
from __future__ import annotations

import os
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from ziro.state import threads_index
from ziro.usage import UsageEvent
from ziro_cli.usage_report import UsageReadError, parse_period, period_start, read_usage
from ziro_cli.usage_store import UsageStore

EVENT = UsageEvent(123, "T", "T", "chat", "p", "m", 100, 25, 10, 5, 0.045)
UNKNOWN = replace(EVENT, input_tokens=None, cached_tokens=None, cache_write_tokens=None,
                  output_tokens=None, cost_usd=None)


@pytest.fixture
def berlin():
    if not hasattr(time, "tzset"):
        pytest.skip("needs tzset")
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("TZ", "Europe/Berlin")
            time.tzset()
            yield
    finally:
        time.tzset()


def test_periods_use_local_days(berlin, tmp_path: Path):
    now = datetime(2026, 4, 1, 14)
    assert period_start("today", now) == datetime(2026, 4, 1).astimezone()
    assert period_start("30d", now) == datetime(2026, 3, 3).astimezone()
    assert period_start("all", now) is period_start("chat", now) is None
    store = UsageStore(tmp_path / "usage.db")
    for ts in (datetime(2026, 3, 31, 23, 59), datetime(2026, 4, 1)):
        store.record(replace(EVENT, ts=ts.timestamp()))
    assert read_usage("today", now=now, path=tmp_path / "usage.db").calls == 1
    assert [parse_period(s) for s in ("", "chat", "week", "7d", "all today")] == [
        "chat", None, None, "7d", None]


def test_seven_days_across_a_clock_change(berlin):
    start = period_start("7d", datetime(2026, 4, 1, 14).astimezone())
    assert start and start.isoformat() == "2026-03-26T00:00:00+01:00"


def test_chat_includes_subagents_and_not_jobs_or_forks(tmp_path, monkeypatch):
    path = tmp_path / "usage.db"
    store = UsageStore(path)
    store.record(EVENT)
    store.record(replace(EVENT, thread_id="T::sub::1", kind="subagent"))
    store.record(replace(EVENT, thread_id="job::1", root_thread="job::1", kind="background"))
    store.record(replace(EVENT, thread_id="fork", root_thread="fork"))
    started = datetime.fromtimestamp(100).astimezone()
    monkeypatch.setattr(threads_index, "load_index", lambda: {"T": {"created_at": started.isoformat()}})
    report = read_usage("chat", thread_id="T", path=path)
    assert report.calls_by_kind == {"chat": 1, "subagent": 1, "background": 0}
    assert report.chat_started == started
    assert read_usage("chat", thread_id="fork", path=path).calls == 1
    monkeypatch.setattr(threads_index, "load_index", lambda: {})
    assert read_usage("all", path=path).calls == 4


def test_unknown_counts_stay_none(tmp_path):
    path = tmp_path / "usage.db"
    UsageStore(path).record(UNKNOWN)
    report = read_usage("all", path=path)
    assert report.calls_without_counts == report.calls_without_cost == 1
    for key in ("input_tokens", "cached_tokens", "cache_write_tokens", "output_tokens", "cost_usd"):
        assert report.to_json()[key] is None


def test_partial_cost_and_json(tmp_path):
    path = tmp_path / "usage #?.db" if os.name != "nt" else tmp_path / "usage.db"
    store = UsageStore(path)
    for event in (EVENT, EVENT, UNKNOWN, replace(UNKNOWN, model="a", kind="background")):
        store.record(event)
    report = read_usage("all", path=path)
    assert report.cost_usd == 0.09
    assert report.calls_without_cost == 2
    assert report.to_json() == {
        "period": "all", "since": None, "recording_started": datetime.fromtimestamp(123).astimezone().isoformat(),
        "calls": 4, "calls_by_kind": {"chat": 3, "subagent": 0, "background": 1},
        "calls_without_counts": 2, "input_tokens": 200, "cached_tokens": 50, "cache_write_tokens": 20,
        "output_tokens": 10, "cost_usd": 0.09, "calls_without_cost": 2,
        "models": [
            {"provider": "p", "model": "m", "calls": 3, "calls_without_counts": 1,
             "input_tokens": 200, "cached_tokens": 50, "cache_write_tokens": 20,
             "output_tokens": 10, "cost_usd": 0.09, "calls_without_cost": 1},
            {"provider": "p", "model": "a", "calls": 1, "calls_without_counts": 1,
             "input_tokens": None, "cached_tokens": None, "cache_write_tokens": None,
             "output_tokens": None, "cost_usd": None, "calls_without_cost": 1},
        ],
    }


def test_missing_file_is_empty_and_stays_missing(tmp_path):
    path = tmp_path / "missing" / "usage.db"
    report = read_usage("30d", path=path)
    assert report.calls == report.input_tokens == report.cached_tokens == report.output_tokens == 0
    assert report.cost_usd is None
    assert not path.parent.exists()


def test_corrupt_file_raises_with_a_reason(tmp_path):
    path = tmp_path / "usage.db"
    path.write_bytes(b"broken database")
    with pytest.raises(UsageReadError, match="not a database"):
        read_usage("all", path=path)


def test_read_leaves_no_files_and_sees_live_wal(tmp_path):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "usage.db"
    store = UsageStore(path)
    store.record(EVENT)
    before = set(tmp_path.iterdir())
    assert read_usage("all", path=path).calls == 1
    assert set(tmp_path.iterdir()) == before
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("SELECT * FROM usage").fetchall()
        store.record(EVENT)
        assert read_usage("all", path=path).calls == 2
