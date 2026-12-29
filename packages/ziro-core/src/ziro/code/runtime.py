"""Runs one script in a separate interpreter process (F60). The only module that knows which interpreter.

``pydantic_monty`` (the ``code`` extra) runs a subset of Python that has no files, network, environment
or processes: a script reaches the outside through the functions it is given, and nothing else. The
settings here come from docs/superpowers/research/2026-12-25-code-runtime-spike.md; each one fixed a
failure seen there. Nothing here may write to stdout or stderr: that breaks the TUI.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import importlib.util
import os
import shlex
import stat
import sys
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, TypedDict
from weakref import WeakKeyDictionary

from ziro.core.paths import resolve_user_root

if TYPE_CHECKING:
    from pydantic_monty import AsyncMonty

MAX_CODE_BYTES = 32_768
MAX_RUN_S = 10.0  # computing only: waiting for a function counts toward no limit
MAX_MEMORY = 128_000_000
MAX_PRINTED_BYTES = 100_000  # kept
MAX_PRINT_FLOOD_BYTES = 1_000_000  # the script is ended here
MAX_TOTAL_VALUES = 100_000  # all `data` given to one script: bytes do not bound what parsed JSON takes
MAX_RESULT_NODES = 200_000  # one value on its way out, see count_values
MAX_ERROR_CHARS = 4_000
MAX_SUSPENSIONS = 2_000
MAX_TOTAL_SLEEP_S = 30.0  # sleep is outside MAX_RUN_S
REQUEST_TIMEOUT_S = 20.0
LIMIT_GRACE_S = 0.5
CHECKOUT_TIMEOUT_S = 60.0
CLOSE_PAUSE_S = 0.25
CLOSE_WAIT_S = 1.0  # for scripts that were cancelled a moment ago
# A script keeps its process while it waits for a child's script. One root needs 1 + p + p^2 + ... for
# max_parallel = p, one term per level that may run code: 4 with the defaults, 13 with one level more.
# shortcut: a fixed number for all roots of an event loop, derive it from the subagent policy when more is needed.
# Too few is an error after CHECKOUT_TIMEOUT_S, never a hang.
MAX_LIVE_SCRIPTS = 32


class ToolResult(TypedDict):
    ok: bool
    text: str
    data: object


ToolFn = Callable[..., Awaitable[ToolResult]]


@dataclass(frozen=True)
class CodeOutcome:
    value: object
    printed: str
    error: str | None


# --- can it run here ---------------------------------------------------------------------------------------


def _monty_binary() -> str | None:
    """The interpreter that belongs to the installed extra, or None. The library's own lookup also takes
    ``MONTY_BIN`` and ``PATH``, which a project's ``.env`` could set."""
    if importlib.util.find_spec("pydantic_monty") is None:
        return None
    try:
        files = importlib.metadata.files("pydantic-monty-runtime") or []
    except importlib.metadata.PackageNotFoundError:
        return None
    for file in files:
        if file.name == "monty":
            found = Path(str(file.locate())).resolve()
            return str(found) if found.is_file() else None
    return None


def unavailable_reason() -> str | None:
    """Why scripts cannot run here, in words for the user, or None when they can."""
    try:
        _wrapper()
    except OSError as exc:
        return str(exc)
    return None


def available() -> bool:
    return unavailable_reason() is None


# --- the wrapper -------------------------------------------------------------------------------------------

# The interpreter is started through a small shell script, for two reasons the trial found: it writes to
# ziro's own stderr when it dies of memory, and a busy one outlives a ziro that was killed.
#
# `exec` keeps the process id, so the pool still kills the interpreter itself. The loop in the background ends
# it once ziro is gone. It holds none of the pipes, and compares parents, never bare process ids: ids get
# reused, but this loop has the interpreter as its parent only while that very process lives, and the
# interpreter has ziro as its parent only while ziro lives.
#
# POSIX sh, for macOS as well, where `ps` stands in for /proc. Only tested on Linux.
_WRAPPER = """#!/bin/sh
# Written by ziro (ziro/code/runtime.py), and compared with what it should be before every script.
worker=$$
ziro=$PPID
(
  PATH=/usr/bin:/bin:$PATH
  parent_of() {
    if [ -r /proc/self/stat ]; then
      line=
      read -r line <"/proc/$1/stat"
      set -- ${line##*) }
      parent=$2
    else
      parent=$(ps -o ppid= -p "$1")
      parent=${parent##* }
    fi
  }
  me=$(exec sh -c 'echo "$PPID"')
  while sleep 1; do
    parent_of "$worker"
    owner=$parent
    parent_of "$me"
    [ "$parent" = "$worker" ] || exit 0
    if [ -n "$owner" ] && [ "$owner" != "$ziro" ]; then
      kill -9 "$worker"
      exit 0
    fi
  done
) </dev/null >/dev/null 2>&1 &
exec /usr/bin/env -i {monty} "$@" 2>/dev/null
"""


def _wrapper_text(binary: str) -> str:
    return _WRAPPER.replace("{monty}", shlex.quote(binary))


def _wrapper() -> Path:
    """The wrapper in ziro's home, written or repaired when it is not exactly what it should be.

    Raises ``OSError`` with a reason for the user when scripts cannot run here."""
    if sys.platform == "win32":
        # No answer yet for a worker that writes to our stderr or outlives us, so no scripts at all.
        raise OSError("running code is not available on Windows yet")
    binary = _monty_binary()
    if binary is None:
        raise OSError(f'running code needs the optional `code` extra: {sys.executable} -m pip install "ziro[code]"')
    folder = resolve_user_root() / "code"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid():
        raise OSError(f"running code is off: {folder} is not a folder you own")
    # both chains: a home that is a link can be swapped where the link is, or where it leads
    for part in {folder, *folder.parents, *folder.resolve().parents}:
        if _others_can_swap(part.stat()):
            raise OSError(f"running code is off: other users can change {part}")
    content = _wrapper_text(binary).encode("utf-8", "surrogateescape")
    # named by content: two ziro versions with one home do not overwrite each other's
    path = folder.resolve() / f"monty-{hashlib.sha256(content).hexdigest()[:16]}"
    try:
        found = path.lstat()
        if (stat.S_ISREG(found.st_mode) and found.st_uid == os.getuid() and stat.S_IMODE(found.st_mode) == 0o500
                and path.read_bytes() == content):
            return path
    except FileNotFoundError:
        pass
    handle, made = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
        os.chmod(made, 0o500)
        os.replace(made, path)
    except OSError:
        os.unlink(made)
        raise
    return path


def _others_can_swap(found: os.stat_result) -> bool:
    """Whether another user than us and root can replace an entry of this folder."""
    if sys.platform == "win32":
        return True
    if found.st_uid not in (0, os.getuid()):
        return True
    if found.st_mode & stat.S_ISVTX:  # as /tmp: everybody writes, only owners rename or delete
        return False
    if found.st_mode & stat.S_IWOTH:
        return True
    if not found.st_mode & stat.S_IWGRP or found.st_gid == 0:
        return False
    import grp
    import pwd

    try:  # many Linux systems give each user a group of their own, and let it write by default
        group, me = grp.getgrgid(found.st_gid), pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return True
    return group.gr_name != me or not set(group.gr_mem) <= {me}


# --- the pool ----------------------------------------------------------------------------------------------


class _Pool:
    """One event loop's workers. None is kept between scripts: a new one takes about 10 ms."""

    def __init__(self, wrapper: Path) -> None:
        from pydantic_monty import AsyncMonty

        self.monty: AsyncMonty = AsyncMonty(
            binary_path=wrapper,
            min_processes=0,
            max_processes=MAX_LIVE_SCRIPTS,
            max_checkouts_per_worker=1,
            checkout_timeout=CHECKOUT_TIMEOUT_S,
            request_timeout=REQUEST_TIMEOUT_S,
            feed_duration_limit_grace=LIMIT_GRACE_S,
        )
        self.opened = asyncio.ensure_future(self.monty.__aenter__())
        self.live = 0


_POOLS: WeakKeyDictionary[asyncio.AbstractEventLoop, _Pool] = WeakKeyDictionary()


async def close_pool() -> None:
    """Close this event loop's pool. Safe to call twice, and without the extra.

    Leaves it open when a script still runs after a short wait: that one belongs to another session on this
    loop, whose own end closes the pool."""
    loop = asyncio.get_running_loop()
    end = loop.time() + CLOSE_WAIT_S
    while (pool := _POOLS.get(loop)) is not None and pool.live and loop.time() < end:
        await asyncio.sleep(0.02)
    if pool is None or pool.live:
        return
    del _POOLS[loop]
    await pool.monty.__aexit__(None, None, None)
    # A thread of the library may still hold the interpreter; on Python 3.11 an exit right now can abort.
    await asyncio.sleep(CLOSE_PAUSE_S)


# --- one script --------------------------------------------------------------------------------------------


async def run_script(
    code: str, functions: Mapping[str, ToolFn], stubs: str, *, started_at: datetime, seed: int
) -> CodeOutcome:
    """Check ``code`` against ``stubs``, run it, and return its last expression.

    Everything that goes wrong in or around the script is ``CodeOutcome.error``; only cancellation
    is raised. No function call outlives this one, however it ends."""
    try:
        size = len(code.encode("utf-8"))
    except UnicodeEncodeError as exc:
        return CodeOutcome(None, "", f"SyntaxError: the code is not valid text: {exc.reason}")
    if size > MAX_CODE_BYTES:
        return CodeOutcome(None, "", f"the code is too long: {size:,} bytes, at most {MAX_CODE_BYTES:,}")
    loop = asyncio.get_running_loop()
    try:
        wrapper = _wrapper()  # before every script: something may have changed the file since
    except OSError as exc:
        return CodeOutcome(None, "", str(exc))
    pool = _POOLS.get(loop)
    if pool is None:
        pool = _POOLS[loop] = _Pool(wrapper)
    pool.live += 1
    try:
        try:
            await asyncio.shield(pool.opened)
        except (RuntimeError, OSError) as exc:
            _POOLS.pop(loop, None)  # the next script tries again
            return CodeOutcome(None, "", f"the script could not start: {exc}")
        return await _run(pool.monty, code, functions, stubs, started_at, seed)
    finally:
        pool.live -= 1


async def _run(
    monty: AsyncMonty, code: str, functions: Mapping[str, ToolFn], stubs: str, started_at: datetime, seed: int
) -> CodeOutcome:
    from pydantic_monty import MontyCrashedError, MontyError, MontyRuntimeError, MontySyntaxError

    kept: list[str] = []
    printed = 0
    calls: set[asyncio.Task[object]] = set()
    over = flooded = False
    feed: asyncio.Future[object] | None = None

    def on_print(_stream: str, text: str) -> None:
        nonlocal printed, flooded
        data = text.encode("utf-8", "replace")
        room = MAX_PRINTED_BYTES - printed
        printed += len(data)
        if room > 0:
            kept.append(data[:room].decode("utf-8", "ignore"))
        if printed > MAX_PRINT_FLOOD_BYTES and feed is not None and not flooded:
            flooded = True  # raising here would not stop the script
            feed.cancel()

    def outcome(value: object, error: str | None = None) -> CodeOutcome:
        cut = f"\n[printed text cut at {MAX_PRINTED_BYTES:,} bytes]" if printed > MAX_PRINTED_BYTES else ""
        if error is not None and len(error) > MAX_ERROR_CHARS:
            half = MAX_ERROR_CHARS // 2
            error = f"{error[:half]}\n[...]\n{error[-half:]}"
        return CodeOutcome(value, "".join(kept) + cut, error)

    def tracked(function: ToolFn) -> ToolFn:
        async def call(*args: object, **kwargs: object) -> ToolResult:
            if over:  # started by the library, but its first step comes only after the script ended
                raise asyncio.CancelledError
            task = asyncio.current_task()
            assert task is not None
            calls.add(task)
            try:
                return await function(*args, **kwargs)
            finally:
                calls.discard(task)

        return call

    try:
        async with monty.checkout(
            limits={
                "max_feed_duration_secs": MAX_RUN_S,
                "max_memory": MAX_MEMORY,
                "max_suspensions": MAX_SUSPENSIONS,
                "max_total_sleep_secs": MAX_TOTAL_SLEEP_S,
            },
            type_check=True,
            type_check_stubs=stubs,
            type_check_format="concise",
            os_policy={"datetime": started_at, "random_start": {"seed": seed}},
        ) as session:
            feed = asyncio.ensure_future(session.feed_run(
                code, external_lookup={name: tracked(fn) for name, fn in functions.items()}, print_callback=on_print,
            ))
            try:
                value = await feed
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if not flooded or (task is not None and task.cancelling()):
                    raise
                return outcome(None, f"the script printed more than {MAX_PRINT_FLOOD_BYTES:,} bytes and was ended")
        try:
            if count_values(value, MAX_RESULT_NODES) > MAX_RESULT_NODES:
                return outcome(None, "the value of the last expression is too large: return only what you need")
        except TypeError as exc:
            return outcome(None, f"the value of the last expression {exc}: return plain data (dict, list, str, numbers)")
        return outcome(value)
    except MontyCrashedError as exc:
        if exc.timed_out:  # a loop inside one built-in operation does not see the time limit
            return outcome(None, f"TimeoutError: the script ran too long, at most {MAX_RUN_S:g} s of computing")
        return outcome(None, f"the script's process ended: {exc}")
    except (MontyRuntimeError, MontySyntaxError) as exc:
        return outcome(None, exc.display("traceback"))
    except MontyError as exc:
        return outcome(None, str(exc))
    except TimeoutError:
        return outcome(None, f"too many scripts are running: none ended within {CHECKOUT_TIMEOUT_S:g} s")
    except (RuntimeError, OSError) as exc:  # the process could not be started
        return outcome(None, f"the script could not start: {exc}")
    finally:
        # The library lets the calls it started run to their end, so they are ended here.
        over = True
        waiting = list(calls)
        for call_task in waiting:
            call_task.cancel()
        if waiting:
            await asyncio.gather(*waiting, return_exceptions=True)


_LEAVES = (type(None), bool, int, float, date, time, timedelta, Decimal, PurePath)


def count_values(value: object, limit: int) -> int:
    """How many values writing ``value`` out would visit, long text counting once more per 1,000 characters.

    Stops soon after ``limit``, so compare with ``>``. A script can build a value that is small in memory
    and endless as text (``x = [x, x]`` forty times, or one long string a thousand times), so this comes
    before ``json.dumps``, for results and for arguments. ``TypeError`` for what is not plain data."""
    count = 1
    stack = [value]
    while stack and count <= limit:
        item = stack.pop()
        if isinstance(item, (str, bytes)):
            count += len(item) // 1000
        elif isinstance(item, dict):
            count += 2 * len(item)
            if count <= limit:  # counted before they are stacked, so the stack stays under the limit too
                stack.extend(item.keys())
                stack.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            count += len(item)
            if count <= limit:
                stack.extend(item)
        elif not isinstance(item, _LEAVES):
            raise TypeError(f"holds a {type(item).__name__}, which is not plain data")
    return count
