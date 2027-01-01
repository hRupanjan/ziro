"""Read-only, per-home model usage reports."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Literal

from ziro.usage import UsageKind
from ziro_cli.usage_store import usage_path

Period = Literal["chat", "today", "7d", "30d", "all"]
USAGE_LINE = "Usage: /usage [today|7d|30d|all]"


class UsageReadError(Exception):
    """The usage database exists but could not be read."""


def parse_period(word: str) -> Period | None:
    if not word:
        return "chat"
    if word in ("today", "7d", "30d", "all"):
        return word
    return None


def period_start(period: Period, now: datetime) -> datetime | None:
    if period in ("chat", "all"):
        return None
    days = {"today": 0, "7d": 6, "30d": 29}[period]
    # Resolve midnight's local offset, which may differ from today's.
    return datetime.combine(now.astimezone().date() - timedelta(days=days), time.min).astimezone()


@dataclass(frozen=True)
class ModelUsage:
    provider: str
    model: str
    calls: int
    calls_without_counts: int
    input_tokens: int | None
    cached_tokens: int | None
    cache_write_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    calls_without_cost: int


def _dollars(cost: float | None) -> float | None:
    return round(cost, 6) if cost is not None else None


@dataclass(frozen=True)
class UsageReport:
    period: Period
    since: datetime | None
    recording_started: datetime | None
    chat_started: datetime | None
    calls_by_kind: dict[UsageKind, int]
    models: tuple[ModelUsage, ...]

    @property
    def calls(self) -> int:
        return sum(m.calls for m in self.models)

    @property
    def calls_without_counts(self) -> int:
        return sum(m.calls_without_counts for m in self.models)

    def _tokens(self, values: Iterable[int | None]) -> int | None:
        known = [v for v in values if v is not None]
        return sum(known) if known or not self.models else None

    @property
    def input_tokens(self) -> int | None:
        return self._tokens(m.input_tokens for m in self.models)

    @property
    def cached_tokens(self) -> int | None:
        return self._tokens(m.cached_tokens for m in self.models)

    @property
    def cache_write_tokens(self) -> int | None:
        return self._tokens(m.cache_write_tokens for m in self.models)

    @property
    def output_tokens(self) -> int | None:
        return self._tokens(m.output_tokens for m in self.models)

    @property
    def cost_usd(self) -> float | None:
        costs = [m.cost_usd for m in self.models if m.cost_usd is not None]
        return sum(costs) if costs else None

    @property
    def calls_without_cost(self) -> int:
        return sum(m.calls_without_cost for m in self.models)

    def to_json(self) -> dict[str, object]:
        return {
            "period": self.period,
            "since": self.since.isoformat() if self.since else None,
            "recording_started": self.recording_started.isoformat() if self.recording_started else None,
            "calls": self.calls,
            "calls_by_kind": self.calls_by_kind,
            "calls_without_counts": self.calls_without_counts,
            "input_tokens": self.input_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": _dollars(self.cost_usd),
            "calls_without_cost": self.calls_without_cost,
            "models": [dict(asdict(m), cost_usd=_dollars(m.cost_usd)) for m in self.models],
        }


def _chat_started(thread_id: str) -> datetime | None:
    from ziro.state.threads_index import load_index

    entry = load_index().get(thread_id)
    stamp = entry.get("created_at") if isinstance(entry, dict) else None
    if isinstance(stamp, str):
        try:
            return datetime.fromisoformat(stamp).astimezone()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def read_usage(period: Period, *, thread_id: str | None = None, now: datetime | None = None,
               path: Path | None = None) -> UsageReport:
    since = period_start(period, now or datetime.now())
    kinds: dict[UsageKind, int] = {"chat": 0, "subagent": 0, "background": 0}
    try:
        path = path or usage_path()
        try:
            before = path.stat()
        except FileNotFoundError:
            return UsageReport(period, since, None, None, kinds, ())
        # Even mode=ro creates sidecars on an idle WAL database. Only skip WAL
        # handling while the file is unchanged and no live journal exists.
        wal = path.with_name(path.name + "-wal")
        if not wal.exists():
            try:
                report = _query(path, period, since, thread_id, immutable=True)
            except sqlite3.Error:
                if not wal.exists() and path.stat().st_mtime_ns == before.st_mtime_ns:
                    raise
            else:
                if not wal.exists() and path.stat().st_mtime_ns == before.st_mtime_ns:
                    return report
        return _query(path, period, since, thread_id, immutable=False)
    except (sqlite3.Error, OSError) as exc:
        raise UsageReadError(str(exc)) from exc


def _query(path: Path, period: Period, since: datetime | None, thread_id: str | None,
           *, immutable: bool) -> UsageReport:
    kinds: dict[UsageKind, int] = {"chat": 0, "subagent": 0, "background": 0}
    where = ""
    params: tuple[str | float | None, ...] = ()
    if period == "chat":
        where, params = "WHERE root_thread = ?", (thread_id,)
    elif since:
        where, params = "WHERE ts >= ?", (since.timestamp(),)
    uri = path.absolute().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.execute("BEGIN")  # Keep all three reads on the same snapshot during a turn.
        first = db.execute("SELECT MIN(ts) FROM usage").fetchone()[0]
        for kind, count in db.execute(f"SELECT kind, COUNT(*) FROM usage {where} GROUP BY kind", params):
            kinds[kind] = count
        rows = db.execute(f"""
            SELECT provider, model, COUNT(*), COUNT(*) - COUNT(input_tokens),
                   SUM(input_tokens), SUM(MIN(cached_tokens, input_tokens)),
                   SUM(cache_write_tokens), SUM(output_tokens), SUM(cost_usd), COUNT(*) - COUNT(cost_usd)
            FROM usage {where} GROUP BY provider, model
            ORDER BY SUM(input_tokens) + SUM(output_tokens) DESC, provider, model
        """, params)
        models = tuple(ModelUsage(*row) for row in rows)
    recorded = datetime.fromtimestamp(first).astimezone() if first is not None else None
    chat = _chat_started(thread_id) if period == "chat" and thread_id else None
    return UsageReport(period, since, recorded, chat, kinds, models)
