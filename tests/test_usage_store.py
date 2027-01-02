"""CLI usage recording, including first use by independent ziro processes."""

from __future__ import annotations

import multiprocessing
import os
import sqlite3
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import astuple, replace
from pathlib import Path
from unittest.mock import patch

import pytest
from loguru import logger

from ziro.usage import UsageEvent
from ziro_cli.usage_store import DB_NAME, UsageStore

EVENT = UsageEvent(123.5, "T::sub::1", "T", "subagent", "openrouter", "m", 13, 3, 0, 2, 0.012)


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "new" / DB_NAME
    store = UsageStore(path)
    assert not path.parent.exists()
    missing = UsageEvent(124, None, None, "background", "p", "m", None, None, None, None, None)
    store.record(EVENT)
    store.record(missing)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("SELECT * FROM usage ORDER BY ts").fetchall() == [astuple(EVENT), astuple(missing)]
    path.unlink()  # A leaked connection keeps this locked on Windows.
    store.record(EVENT)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM usage").fetchall() == [astuple(EVENT)]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_files_are_owner_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / DB_NAME
    connect = sqlite3.connect
    modes = {}

    def inspect(path, **kwargs):
        modes[""] = stat.S_IMODE(path.stat().st_mode)
        return connect(path, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", inspect)
    UsageStore(path).record(EVENT)
    with closing(connect(path)) as db:
        db.execute("SELECT * FROM usage").fetchall()
        for suffix in ("-wal", "-shm"):
            modes[suffix] = stat.S_IMODE(path.with_name(DB_NAME + suffix).stat().st_mode)
    assert modes == {"": 0o600, "-wal": 0o600, "-shm": 0o600}


def _write_batch(path, start, barrier):
    store = UsageStore(path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        barrier.wait(timeout=30)
        list(pool.map(store.record, [replace(EVENT, ts=i) for i in range(start, start + 40)]))


def test_two_processes_and_many_threads(tmp_path: Path) -> None:
    path = tmp_path / "new" / DB_NAME
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    processes = [ctx.Process(target=_write_batch, args=(path, start, barrier)) for start in (0, 40)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=45)
        assert process.exitcode == 0
    with closing(sqlite3.connect(path)) as db:
        assert [ts for ts, in db.execute("SELECT ts FROM usage ORDER BY ts")] == list(range(80))


@pytest.mark.parametrize("existing", [False, True])
def test_lock_deadline_and_cooldown(tmp_path: Path, existing: bool) -> None:
    path = tmp_path / DB_NAME
    now = 10.0
    store = UsageStore(path, clock=lambda: now)
    if existing:
        store.record(EVENT)
    with closing(sqlite3.connect(path)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        store.record(EVENT)
        assert time.monotonic() - start < 1.5
        lock.rollback()
        if existing:
            assert lock.execute("SELECT COUNT(*) FROM usage").fetchone() == (1,)
    path.unlink()
    now += 29
    with patch.object(sqlite3, "connect") as connect:
        store.record(EVENT)
        connect.assert_not_called()
    assert not path.exists()
    now += 1
    store.record(EVENT)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM usage").fetchall() == [astuple(EVENT)]


def test_first_write_shares_one_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    waits = []
    connect = sqlite3.connect

    def trace(sql: str) -> None:
        nonlocal now
        if sql.startswith("PRAGMA busy_timeout"):
            waits.append(int(sql.split("=")[1]))
            now += 0.125

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(trace)
        return db

    monkeypatch.setattr(sqlite3, "connect", traced)
    monkeypatch.setattr("ziro_cli.usage_store.monotonic", lambda: now)
    UsageStore(tmp_path / DB_NAME).record(EVENT)
    assert len(waits) >= 5
    assert all(0 <= wait <= 1000 - 125 * i for i, wait in enumerate(waits))


@pytest.mark.parametrize("failure", ["corrupt", "directory", "read-only", "full"])
def test_io_failure_logs_only_type_once_and_recovers(
    tmp_path: Path, failure: str, capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "private-marker" / DB_NAME
    store = UsageStore(path)
    if failure == "corrupt":
        path.parent.mkdir()
        path.write_bytes(b"private-marker" * 100)
    elif failure == "directory":
        path.parent.touch()

    connect = sqlite3.connect

    def constrained(*args, **kwargs):
        db = connect(*args, **kwargs)
        if failure == "read-only":
            db.execute("PRAGMA query_only=ON")
        elif failure == "full":
            db.execute("PRAGMA max_page_count=1")
        return db

    log: list[str] = []
    sink = logger.add(log.append, format="{message}", level="TRACE")
    try:
        with patch.object(sqlite3, "connect", constrained):
            store.record(EVENT)
            store.record(EVENT)
    finally:
        logger.remove(sink)
    assert capsys.readouterr() == ("", "")
    expected = {"corrupt": "DatabaseError", "directory": "FileExistsError"}.get(failure, "OperationalError")
    assert log == [f"usage not recorded: {expected}\n"]
    if failure == "directory":
        path.parent.unlink()
    else:
        path.unlink()
    store.record(EVENT)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM usage").fetchall() == [astuple(EVENT)]
