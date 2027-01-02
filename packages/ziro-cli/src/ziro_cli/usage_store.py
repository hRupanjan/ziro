"""Per-home SQLite listener for completed model calls."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

from loguru import logger

from ziro.core.paths import resolve_user_data_dir
from ziro.usage import UsageEvent, set_default_usage_listener

DB_NAME = "usage.db"

# shortcut: full scan, add an index when a year of rows reads slowly
_CREATE = """CREATE TABLE IF NOT EXISTS usage (
    ts REAL NOT NULL, thread_id TEXT, root_thread TEXT, kind TEXT NOT NULL, provider TEXT NOT NULL,
    model TEXT NOT NULL, input_tokens INTEGER, cached_tokens INTEGER, cache_write_tokens INTEGER,
    output_tokens INTEGER, cost_usd REAL)"""
_INSERT = "INSERT INTO usage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"


def usage_path() -> Path:
    return resolve_user_data_dir() / DB_NAME


def install() -> None:
    set_default_usage_listener(UsageStore(usage_path()).record)


def _locked(error: Exception) -> bool:
    # Extended result codes carry the primary code in the low byte.
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class UsageStore:
    def __init__(self, path: Path, *, clock: Callable[[], float] = monotonic) -> None:
        self._path = path
        self._clock = clock
        self._retry_at = 0.0
        self._warned = False
        self._lock = Lock()

    def record(self, event: UsageEvent) -> None:
        try:
            deadline = monotonic() + 1
            with self._lock:
                if self._clock() < self._retry_at:
                    return
            self._write(event, deadline)
        except Exception as error:
            with self._lock:
                if _locked(error):
                    self._retry_at = self._clock() + 30
                if self._warned:
                    return
                self._warned = True
            # Below Loguru's default stderr sink. The CLI routes these records to file.
            with suppress(Exception):
                logger.trace("usage not recorded: {}", type(error).__name__)

    def _write(self, event: UsageEvent, deadline: float) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Closing a second fd for an existing database drops the process's POSIX locks.
        with suppress(FileExistsError):
            os.close(os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))

        row = (event.ts, event.thread_id, event.root_thread, event.kind, event.provider, event.model,
               event.input_tokens, event.cached_tokens, event.cache_write_tokens, event.output_tokens,
               event.cost_usd)
        with closing(sqlite3.connect(self._path, isolation_level=None, timeout=0)) as db:
            def execute(sql: str, params: tuple = ()) -> None:
                remaining = max(0, int((deadline - monotonic()) * 1000))
                db.execute(f"PRAGMA busy_timeout={remaining}")
                db.execute(sql, params)

            execute("PRAGMA synchronous=NORMAL")
            try:
                execute(_INSERT, row)
                return
            except sqlite3.OperationalError as error:
                if str(error) != "no such table: usage":
                    raise

            # Two first writers upgrading to WAL can get BUSY without a busy-handler wait.
            while True:
                try:
                    execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as error:
                    left = deadline - monotonic()
                    if not _locked(error) or left <= 0:
                        raise
                    sleep(min(left, 0.01))
            execute(_CREATE)
            execute(_INSERT, row)
