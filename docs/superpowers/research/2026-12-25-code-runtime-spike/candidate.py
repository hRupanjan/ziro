# mypy: ignore-errors
"""Trial helper, not product code: one script run with the settings the report recommends."""

import asyncio
import atexit
import os
import shlex
import shutil
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic_monty import AsyncMonty, MontyCrashedError, MontyError
from pydantic_monty._binary import find_monty_binary

MAX_RUN_S = 10.0
MAX_MEMORY = 128_000_000
MAX_PRINTED_BYTES = 100_000  # kept
MAX_PRINT_FLOOD = 1_000_000  # the script is ended here
MAX_SUSPENSIONS = 2_000
MAX_TOTAL_SLEEP_S = 30.0
REQUEST_TIMEOUT_S = 20.0
LIMIT_GRACE_S = 0.5
CLOSE_PAUSE_S = 0.25
CHECKOUT_TIMEOUT_S = 60.0
MAX_VALUE_NODES = 200_000


# `exec` keeps the pid, so the pool still kills the worker itself. The loop in the background ends a busy
# worker whose ziro is gone (row S10): it holds none of the pipes, and ends when either process does.
WRAPPER = """#!/bin/sh
parent=$PPID
( while kill -0 $$ && kill -0 $parent; do sleep 1; done; kill -9 $$ ) </dev/null >/dev/null 2>&1 &
exec env -i {monty} "$@" 2>/dev/null
"""


def quiet_binary() -> str:
    """A wrapper that drops the worker's stderr, which it otherwise shares with ziro (row C8)."""
    path = Path(tempfile.mkdtemp(prefix="f60-")) / "monty"
    atexit.register(shutil.rmtree, path.parent, ignore_errors=True)
    path.write_text(WRAPPER.replace("{monty}", shlex.quote(find_monty_binary())))
    path.chmod(0o700)
    return str(path)


@asynccontextmanager
async def make_pool(max_processes: int = 8, checkout_timeout: float = CHECKOUT_TIMEOUT_S, close_pause: float = CLOSE_PAUSE_S, **kw) -> AsyncIterator[AsyncMonty]:
    kw.setdefault("binary_path", quiet_binary())
    kw.setdefault("max_checkouts_per_worker", 1)
    kw.setdefault("request_timeout", REQUEST_TIMEOUT_S)
    kw.setdefault("min_processes", 0)
    kw.setdefault("feed_duration_limit_grace", LIMIT_GRACE_S)
    try:
        async with AsyncMonty(max_processes=max_processes, checkout_timeout=checkout_timeout, **kw) as pool:
            yield pool
    finally:
        # A library thread may still hold the interpreter; on Python 3.11 an exit right now can abort (row X4).
        await asyncio.sleep(close_pause)


@dataclass
class Outcome:
    value: object
    printed: str
    error: str | None
    error_type: str = ""


async def run_script(
    pool: AsyncMonty,
    code: str,
    functions: Mapping[str, Callable[..., Awaitable[object]]] | None = None,
    stubs: str | None = None,
    *,
    started_at: datetime = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    seed: int = 7,
    max_run_s: float = MAX_RUN_S,
    max_memory: int = MAX_MEMORY,
    on_pid: Callable[[int | None], None] | None = None,
) -> Outcome:
    printed: list[str] = []
    size = 0
    live: set[asyncio.Task] = set()
    closed = flooded = False
    feed: asyncio.Task | None = None

    def on_print(_stream: str, text: str) -> None:
        nonlocal size, flooded
        room = max(0, MAX_PRINTED_BYTES - size)
        data = text.encode("utf-8", "replace")
        size += len(data)
        printed.append(data[:room].decode("utf-8", "ignore"))
        if size > MAX_PRINT_FLOOD and not flooded:
            # Raising here does not stop the script: a print loop runs on to its time limit (row S5).
            flooded = True
            feed.cancel()

    def tracked(fn):
        async def call(*args, **kwargs):
            if closed:  # scheduled by the library, first step only after the script was over
                raise asyncio.CancelledError
            task = asyncio.current_task()
            live.add(task)
            try:
                return await fn(*args, **kwargs)
            finally:
                live.discard(task)

        return call

    lookup = {name: tracked(fn) for name, fn in (functions or {}).items()}
    try:
        async with pool.checkout(
            limits={
                "max_feed_duration_secs": max_run_s,
                "max_memory": max_memory,
                "max_suspensions": MAX_SUSPENSIONS,
                "max_total_sleep_secs": MAX_TOTAL_SLEEP_S,
            },
            type_check=stubs is not None,
            type_check_stubs=stubs,
            type_check_format="concise",
            os_policy={"datetime": started_at, "random_start": {"seed": seed}},
        ) as session:
            if on_pid:
                on_pid(session.worker_pid)
            feed = asyncio.ensure_future(session.feed_run(code, external_lookup=lookup, print_callback=on_print))
            try:
                value = await feed
            except asyncio.CancelledError:
                if not flooded or asyncio.current_task().cancelling():
                    raise
                return Outcome(None, "".join(printed), f"printed more than {MAX_PRINT_FLOOD} bytes", "PrintLimit")
            return Outcome(value, "".join(printed), None)
    except (MontyError, TimeoutError) as exc:
        kind = type(exc).__name__
        if isinstance(exc, MontyError) and not isinstance(exc, MontyCrashedError):
            kind = type(exc.exception()).__name__
        return Outcome(None, "".join(printed), str(exc), kind)
    finally:
        # The library does not wait for these (row S8), so the bridge must.
        closed = True
        waiting = list(live)
        for task in waiting:
            task.cancel()
        if waiting:
            await asyncio.gather(*waiting, return_exceptions=True)


def fits(value: object, max_nodes: int = MAX_VALUE_NODES) -> bool:
    """False when writing `value` out as text would visit too many nodes (row X1)."""
    stack, seen = [value], 0
    while stack:
        seen += 1
        if seen > max_nodes:
            return False
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            if len(item) > max_nodes:
                return False
            stack.extend(item)
    return True


def rss_mb(pid: int | str = "self") -> float:
    try:
        with open(f"/proc/{pid}/status") as handle:
            for line in handle:
                if line.startswith("VmRSS"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def worker_pids(parent: int | None = None) -> list[int]:
    """Live monty workers, of one parent or of anybody."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            exe = os.readlink(entry / "exe")
        except OSError:
            continue
        state, ppid = stat.rsplit(")", 1)[1].split()[:2]
        if exe.split(" ")[0].endswith("/monty") and state != "Z" and (parent is None or int(ppid) == parent):
            found.append(int(entry.name))
    return found
