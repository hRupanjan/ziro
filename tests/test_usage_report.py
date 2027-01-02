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
from ziro_cli.usage_report import (ModelUsage, UsageReadError, UsageReport, parse_period, percents,
                                   period_start, read_usage, render_usage, split_cells)
from ziro_cli.usage_store import UsageStore

# Windows cannot convert timestamps near the Unix epoch to local time.
BASE = 1_700_000_000
EVENT = UsageEvent(BASE + 123, "T", "T", "chat", "p", "m", 100, 25, 10, 5, 0.045)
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
    started = datetime.fromtimestamp(BASE + 100).astimezone()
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
        "period": "all", "since": None, "recording_started": datetime.fromtimestamp(EVENT.ts).astimezone().isoformat(),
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


@pytest.mark.parametrize("initialized", [False, True])
def test_database_before_first_table_is_empty_and_unchanged(tmp_path, initialized):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "usage.db"
    path.touch()
    if initialized:
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
    before = path.read_bytes()
    assert read_usage("all", path=path) == read_usage("all", path=tmp_path / "missing.db")
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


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


@pytest.mark.parametrize("parts", [(371000, 41300, 18900), (1, 1, 1), (999999, 1, 0), (0, 0, 5), (0, 0, 0)])
def test_percents_and_cells(parts):
    assert sum(percents(parts)) == (100 if any(parts) else 0)
    for width in (3, 10, 40):
        cells = split_cells(parts, width)
        assert sum(cells) == (width if any(parts) else 0)
        assert [bool(n) for n in cells] == [bool(n) for n in parts]
    assert percents([1, 1, 1]) == [34, 33, 33]


def sketch() -> UsageReport:
    return UsageReport("chat", None, None, None, {"chat": 31, "subagent": 12, "background": 3}, (
        ModelUsage("openrouter", "anthropic/claude-haiku-5.5", 37, 0, 390100, 356000, 12000, 17200, 0.09, 0),
        ModelUsage("ollama", "qwen3", 9, 0, 22200, 15000, 0, 1700, None, 9),
    ))


def test_the_spec_sketch():
    assert render_usage(sketch(), width=84).plain == """█████████████████████████████████▓▓▓▓░░░
█ Cached 371,000 (86%)   ▓ New input 41,300 (10%)   ░ Output 18,900 (4%)

46 calls: 31 chat, 12 subagents, 3 background

Model                                   Cached  New input  Output   Cost
openrouter/anthropic/claude-haiku-5.5  356,000     34,100  17,200  $0.09
ollama/qwen3                            15,000      7,200   1,700

Cost covers 1 of 2 models. The others do not report it."""


@pytest.mark.parametrize("width", [16, 30, 40, 50, 64, 84])
@pytest.mark.parametrize("blocks", [True, False])
def test_narrow_window(width, blocks):
    from rich.cells import cell_len

    report = sketch()
    wide = replace(report.models[0], model="模型" * 50)
    for value in (report, replace(report, models=(wide,))):
        text = render_usage(value, width=width, blocks=blocks).plain
        assert all(cell_len(line) <= width for line in text.splitlines())
        assert "356,000" in text and "$0.09" in text
        if width == 50:
            assert ("…" if blocks else "...") in text
        if not blocks:
            assert text.isascii()


def test_special_cases(tmp_path):
    path = tmp_path / "usage.db"
    UsageStore(path).record(UNKNOWN)
    today = read_usage("today", path=path)
    assert render_usage(today, width=84).plain == "No usage recorded for this period."
    report = read_usage("all", path=path)
    text = render_usage(report, width=84).plain
    assert "1 call: 1 chat" in text and "not reported" in text
    assert "1 call did not report its tokens, so the totals are too low." in text
    assert "█" not in text and "Cost" not in text
    assert text.endswith(f"Recording started on {report.recording_started:%Y-%m-%d}.")
    for start, show in ((100, True), (200, False)):
        chat = replace(report, period="chat", chat_started=datetime.fromtimestamp(BASE + start).astimezone())
        assert ("Recording started" in render_usage(chat, width=84).plain) == show
    UsageStore(path).record(EVENT)
    text = render_usage(read_usage("all", path=path), width=84).plain
    assert "Cached 25" in text and "New input 75" in text and "Output 5" in text
    assert "+ means some calls did not report a cost." in text


@pytest.mark.parametrize(("cost", "expected"), [(0.09, "$0.09"), (0.0042, "$0.0042"), (0.00001, "<$0.0001"),
                                               (0, "$0.00")])
def test_cost_text(cost, expected):
    report = sketch()
    model = replace(report.models[0], cost_usd=cost, calls_without_cost=1)
    assert expected + "+" in render_usage(replace(report, models=(model,)), width=84).plain


def test_model_name_is_not_markup():
    report = sketch()
    model = replace(report.models[0], model="[red]x\x1b[0m\r\n\u202e")
    text = render_usage(replace(report, models=(model,)), width=84)
    assert "openrouter/[red]x " in text.plain
    assert "\x1b" not in text.plain and "\u202e" not in text.plain
    assert not any(span.style == "red" for span in text.spans)


def test_unreported_cache_split_and_overreported_cache_reads(tmp_path):
    path = tmp_path / "usage.db"
    store = UsageStore(path)
    store.record(replace(EVENT, cached_tokens=None, cache_write_tokens=None))
    report = read_usage("all", path=path)
    assert report.cached_tokens is report.cache_write_tokens is None
    text = render_usage(report, width=84).plain
    assert "Cached 0" not in text and "Input 100" in text and "?" in text
    store.record(replace(EVENT, model="other", cached_tokens=150))
    report = read_usage("all", path=path)
    assert report.cached_tokens == 100
    text = render_usage(report, width=84).plain
    assert "Cached 100" in text and "New input 100" in text and "Output 10" in text
