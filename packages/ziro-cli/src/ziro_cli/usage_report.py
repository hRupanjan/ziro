"""Read-only, per-home model usage reports."""
from __future__ import annotations

import sqlite3
import textwrap
from collections.abc import Iterable, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Literal

from rich.cells import cell_len, set_cell_size
from rich.text import Text

from ziro.plugins.text import strip_ansi
from ziro.usage import UsageKind
from ziro_cli.usage_store import usage_path

Period = Literal["chat", "today", "7d", "30d", "all"]
PERIODS: tuple[Period, ...] = ("chat", "today", "7d", "30d", "all")
USAGE_LINE = "Usage: /usage [today|7d|30d|all]"


class UsageReadError(Exception):
    """The usage database exists but could not be read."""


def parse_period(word: str) -> Period | None:
    if not word:
        return "chat"
    return next((period for period in PERIODS[1:] if period == word), None)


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
        db.execute("BEGIN")  # Keep all reads on the same snapshot during a turn.
        # The first writer creates the file before it creates the table.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage'").fetchone():
            return UsageReport(period, since, None, None, kinds, ())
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


def _apportion(parts: Sequence[int], width: int) -> list[int]:
    total = sum(parts)
    if not total:
        return [0] * len(parts)
    cells = [n * width // total for n in parts]
    order = sorted(range(len(parts)), key=lambda i: parts[i] * width % total, reverse=True)
    for i in order[:width - sum(cells)]:
        cells[i] += 1
    return cells


def percents(parts: Sequence[int]) -> list[int]:
    return _apportion(parts, 100)


def split_cells(parts: Sequence[int], width: int) -> list[int]:
    minimum = [int(n > 0) for n in parts]
    remaining = width - sum(minimum)
    if remaining < 0:
        return _apportion(parts, width)
    return [a + b for a, b in zip(minimum, _apportion(parts, remaining))]


def _cost(model: ModelUsage) -> str:
    cost = model.cost_usd
    if cost is None:
        return ""
    if 0 < cost < 0.0001:
        amount = "<$0.0001"
    else:
        amount = f"${cost:.4f}" if 0 < cost < 0.01 else f"${cost:.2f}"
    return amount + ("+" if model.calls_without_cost else "")


def _parts(usage: UsageReport | ModelUsage) -> tuple[int, int, int]:
    inputs = usage.input_tokens or 0
    cached = min(usage.cached_tokens or 0, inputs)
    return cached, inputs - cached, usage.output_tokens or 0


_LABELS = ("Cached", "New input", "Output")


def _table(models: tuple[ModelUsage, ...], width: int, blocks: bool) -> list[str]:
    headers = [*_LABELS]
    if any(m.cost_usd is not None for m in models):
        headers.append("Cost")
    rows = []
    for model in models:
        name = "".join(c for c in strip_ansi(f"{model.provider}/{model.model}") if c.isprintable())
        if not blocks:
            name = name.encode("ascii", "replace").decode()
        values = [f"{n:,}" for n in _parts(model)]
        if model.input_tokens is None:
            values = ["", "not reported", ""]
        elif model.cached_tokens is None:
            values[0] = "?"
        if len(headers) == 4:
            values.append(_cost(model))
        rows.append((name, values))
    widths = [max(map(len, column)) for column in zip(headers, *(v for _, v in rows))]
    space = width - sum(widths) - 2 * len(headers)
    name_width = min(space, max(5, max(cell_len(name) for name, _ in rows)))
    lines = []
    for name, values in [("Model", headers), *rows]:
        limit = name_width if space >= 5 else width
        if cell_len(name) > limit:
            dots = "…" if blocks else "." * min(3, limit)
            name = set_cell_size(name, limit - len(dots)) + dots
        if space >= 5:
            cells = [value.rjust(size) for value, size in zip(values, widths)]
            lines.append("  ".join([set_cell_size(name, name_width), *cells]).rstrip())
        elif values is not headers:
            lines.append(name)
            for label, value in zip(headers, values):
                if value:
                    line = value if value == "not reported" else f"{label} {value}"
                    lines.extend(textwrap.wrap(line, width))
    return lines


def render_usage(report: UsageReport, *, width: int, blocks: bool = True,
                 styles: tuple[str, str, str] = ("green", "yellow", "cyan")) -> Text:
    width = max(1, width)
    sections: list[Text] = []
    parts = _parts(report)
    if sum(parts):
        symbols = "█▓░" if blocks else "#=-"
        bar = Text()
        for symbol, count, style in zip(symbols, split_cells(parts, min(40, width)), styles):
            bar.append(symbol * count, style)
        legend: list[Text] = []
        for symbol, label, n, pct, style in zip(symbols, _LABELS, parts, percents(parts), styles):
            if report.cached_tokens is None:
                if label == "Cached":
                    continue
                if label == "New input":
                    label = "Input"
            legend.append(Text(textwrap.fill(f"{symbol} {label} {n:,} ({pct}%)", width), style))
        separator = Text("   ") if sum(map(len, legend)) + 3 * (len(legend) - 1) <= width else Text("\n")
        bar.append("\n").append(separator.join(legend))
        sections.append(bar)

    if report.calls:
        kinds = []
        for kind, count in report.calls_by_kind.items():
            if count:
                label = "subagents" if kind == "subagent" and count != 1 else kind
                kinds.append(f"{count} {label}")
        calls = "call" if report.calls == 1 else "calls"
        summary = textwrap.fill(f"{report.calls} {calls}: " + ", ".join(kinds), width)
        missing = report.calls_without_counts
        if missing:
            subject = "1 call did not report its" if missing == 1 else f"{missing} calls did not report their"
            summary += "\n" + textwrap.fill(f"{subject} tokens, so the totals are too low.", width)
        sections.append(Text(summary))
        sections.append(Text("\n".join(_table(report.models, width, blocks))))
        priced = [m for m in report.models if m.cost_usd is not None]
        notes = []
        if any(m.input_tokens is not None and m.cached_tokens is None for m in report.models):
            notes.append("? means the cache split is unknown. New input includes all input for those models.")
        if priced and len(priced) < len(report.models):
            notes.append(f"Cost covers {len(priced)} of {len(report.models)} models. The others do not report it.")
        if any(m.calls_without_cost for m in priced):
            notes.append("+ means some calls did not report a cost.")
        if notes:
            sections.append(Text(textwrap.fill(" ".join(notes), width)))
    else:
        sections.append(Text(textwrap.fill("No usage recorded for this period.", width)))

    start = report.chat_started if report.period == "chat" else report.since
    first = report.recording_started
    if first and (report.period == "all" or (start and start < first)):
        sections.append(Text(textwrap.fill(f"Recording started on {first:%Y-%m-%d}.", width)))
    return Text("\n\n").join(sections)


def supports_blocks(encoding: str | None) -> bool:
    try:
        "█▓░".encode(encoding or "ascii")
    except (LookupError, UnicodeEncodeError):
        return False
    return True
