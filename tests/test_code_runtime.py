"""The script runtime (F60 Task 3). Needs the `code` extra, except for the tests at the top.

Bounds on time are wide on purpose: shared machines and CI are slow. They tell "stopped" from
"never stopped", not fast from slow.
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

import pytest

from ziro.code import runtime
from ziro.code.stubs import HEADER

HAS_EXTRA = importlib.util.find_spec("pydantic_monty") is not None
needs_extra = pytest.mark.skipif(not HAS_EXTRA or sys.platform == "win32", reason="needs the `code` extra on Linux or macOS")
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")

ANY = "async def f(**kw: Any) -> Any: ...\nasync def g(**kw: Any) -> Any: ...\n"
START = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
SLOW = 60.0  # far more than anything here needs
T = TypeVar("T")


def test_the_extra_is_installed_where_ci_says_so() -> None:
    """The skips below must not hide a CI job that lost the extra."""
    if os.environ.get("ZIRO_REQUIRE_CODE_EXTRA"):
        assert HAS_EXTRA and runtime.available(), runtime.unavailable_reason()


def test_importing_ziro_does_not_import_the_interpreter() -> None:
    code = "import sys, ziro.code.runtime as r, ziro.code.stubs; r.available(); print('pydantic_monty' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip() == "False"


def test_without_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_monty_binary", lambda: None)
    assert not runtime.available()
    assert "ziro[code]" in (runtime.unavailable_reason() or "")

    async def go() -> runtime.CodeOutcome:
        out = await runtime.run_script("1", {}, "", started_at=START, seed=1)
        await runtime.close_pool()
        return out

    assert "ziro[code]" in (asyncio.run(go()).error or "")


def test_windows_is_off_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert not runtime.available()
    assert "Windows" in (runtime.unavailable_reason() or "")


def test_count_values() -> None:
    assert runtime.count_values({"a": [1, 2, None]}, 100) == 6
    shared: list[object] = [1]
    for _ in range(40):
        shared = [shared, shared]
    assert runtime.count_values(shared, 1000) > 1000
    assert runtime.count_values([0] * 5000, 1000) > 1000
    # small in memory, 200 GB once written out
    assert runtime.count_values(["x" * 1_000_000] * 1000, 200_000) > 200_000
    assert runtime.count_values("x" * 16_000_000, 200_000) < 200_000
    deep: list[object] = []
    for _ in range(100_000):
        deep = [deep]
    assert runtime.count_values(deep, 200_000) == 100_001
    with pytest.raises(TypeError, match="object"):
        runtime.count_values([object()], 100)


# --- with the interpreter --------------------------------------------------------------------------------


def play(
    code: str, functions: Mapping[str, Callable[..., Awaitable[Any]]] | None = None, stubs: str = ANY,
    *, started_at: datetime = START, seed: int = 7,
) -> runtime.CodeOutcome:
    return drive(script(code, functions, stubs, started_at=started_at, seed=seed))


def script(
    code: str, functions: Mapping[str, Callable[..., Awaitable[Any]]] | None = None, stubs: str = ANY,
    *, started_at: datetime = START, seed: int = 7,
) -> Coroutine[Any, Any, runtime.CodeOutcome]:
    return runtime.run_script(textwrap.dedent(code), functions or {}, HEADER + stubs, started_at=started_at, seed=seed)


def drive(main: Coroutine[Any, Any, T]) -> T:
    async def go() -> T:
        try:
            return await asyncio.wait_for(main, SLOW)
        finally:
            await runtime.close_pool()

    return asyncio.run(go())


async def until(what: Callable[[], object], timeout: float = SLOW) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        await asyncio.sleep(0.02)
    return False


def processes(home: Path | None = None) -> list[int]:
    """Workers and watchers started through the wrapper of `home` (default: this test's)."""
    folder = str((home or Path(os.environ["ZIRO_HOME"])).resolve()).encode()
    binary = str(runtime._monty_binary()).encode()
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / "cmdline").read_bytes()
            state = (entry / "stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if state != "Z" and (folder in command or (home is None and command.startswith(binary) and _parent(int(entry.name)) == os.getpid())):
            found.append(int(entry.name))
    return found


def _parent(pid: int) -> int:
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])


def worker_of(parent: int) -> int | None:
    """The interpreter `parent` started, once the wrapper has become it."""
    binary = str(runtime._monty_binary()).encode()
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and _parent(int(entry.name)) == parent and (entry / "cmdline").read_bytes().startswith(binary):
                return int(entry.name)
        except OSError:
            pass
    return None


@needs_extra
def test_last_expression_is_the_value() -> None:
    async def f(**kw: Any) -> Any:
        return {"ok": True, "text": "x", "data": kw}

    out = play("r = await f(a=1)\nprint('hello')\n{'n': [1, 2], 'r': r['data']}", {"f": f})
    assert out == runtime.CodeOutcome({"n": [1, 2], "r": {"a": 1}}, "hello\n", None)


@needs_extra
def test_wrong_argument_name_is_an_error_before_any_call() -> None:
    calls: list[object] = []

    async def read_file(**kw: Any) -> Any:
        calls.append(kw)
        return {"ok": True, "text": "x", "data": None}

    stub = "async def read_file(*, path: str) -> ToolResult: ...\n"
    out = play('await read_file(path="a")\nawait read_file(pth="a")', {"read_file": read_file}, stub)
    assert ":2:" in (out.error or "") and "pth" in (out.error or "") and not calls
    out = play('r = await read_file(path="a")\nr["txt"]', {"read_file": read_file}, stub)
    assert "txt" in (out.error or "") and not calls
    assert play('r = await read_file(path="a")\nr["text"]', {"read_file": read_file}, stub).value == "x"


@needs_extra
def test_a_script_error_names_the_line() -> None:
    out = play("x = 1\nprint('before')\nraise ValueError('boo')")
    assert out.value is None and out.printed == "before\n"
    assert "line 3" in (out.error or "") and "ValueError: boo" in (out.error or "")
    assert "main.py:2:" in (play("x = 1\ndef").error or "")


@needs_extra
@pytest.mark.parametrize("code", [
    "open({file!r}).read()", "import pathlib\npathlib.Path({file!r}).read_text()", "import os\nos.environ['CANARY']",
    "import os\nos.getenv('CANARY')", "import subprocess", "import socket", "import numpy", "import os\nos.listdir('/')",
])
def test_no_files_env_network_or_imports(code: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "f").write_text("CANARY-file")
    monkeypatch.setenv("CANARY", "CANARY-env")
    out = play(code.format(file=str(tmp_path / "f")))
    assert "CANARY-" not in f"{out.value}{out.printed}{out.error}"
    assert out.error or out.value is None


@needs_extra
def test_endless_loop_ends_and_the_event_loop_stays_responsive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "MAX_RUN_S", 1.5)

    async def go() -> tuple[runtime.CodeOutcome, int]:
        ticks = 0
        task = asyncio.create_task(script("while True: pass"))
        while not task.done():
            await asyncio.sleep(0.05)
            ticks += 1
        return task.result(), ticks

    out, ticks = drive(go())
    assert "TimeoutError" in (out.error or "")
    assert ticks >= 5  # 30 on a free machine; 0 or 1 when the loop is blocked


@needs_extra
def test_a_loop_inside_one_operation_ran_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "MAX_RUN_S", 1.0)
    out = play("x = 7 ** (3 * 10**7)\nlen(str(x))")  # must outlast the limit and its grace on a fast machine
    assert "ran too long" in (out.error or "")


@needs_extra
def test_waiting_for_a_function_uses_up_no_run_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "MAX_RUN_S", 1.0)

    async def f() -> Any:
        await asyncio.sleep(2)
        return 1

    assert play("await f()", {"f": f}).value == 1


@needs_extra
@pytest.mark.parametrize("code", ["'x' * 10**10", "x = []\nwhile True: x.append('a' * 1000)"])
def test_memory_bomb_is_an_error(code: str) -> None:
    assert "MemoryError" in (play(code).error or "")


@needs_extra
def test_a_value_that_is_huge_when_written_out_is_an_error() -> None:
    assert "too large" in (play("x = [1]\nfor _ in range(40): x = [x, x]\nx").error or "")
    assert "too large" in (play("s = 'x' * 1_000_000\n[s] * 1000").error or "")
    assert "plain data" in (play("class A: pass\n[A()]").error or "")


@needs_extra
def test_code_that_is_too_long_or_not_text_is_an_error() -> None:
    assert "32,768" in (play("#" * 40_000).error or "")
    assert play("'\ud800'").error


@needs_extra
def test_nothing_reaches_stdout_or_stderr(capfd: pytest.CaptureFixture[str]) -> None:
    async def go() -> list[runtime.CodeOutcome]:
        async def give() -> Any:
            return "a" * 200_000_000

        return [
            await script("await f()\n1", {"f": give}),  # the worker is ended by its hard memory limit
            await script("x: list = [" + "1," * 10_000 + "]\nwhile True: x = [x, list(x)]"),
            await script("import sys\nprint('out')\nprint('err', file=sys.stderr)\n1 / 0"),
            await script("def"),
        ]

    outs = drive(go())
    assert "terminated" in (outs[0].error or ""), outs[0]  # or this test proves nothing
    assert outs[2].printed == "out\nerr\n"
    assert all(out.error for out in outs)
    assert capfd.readouterr() == ("", "")


@needs_extra
def test_nested_scripts_do_not_deadlock() -> None:
    async def child(level: int) -> Any:
        async def f() -> Any:
            return await child(level - 1)

        code = "import asyncio\nsum(await asyncio.gather(*[f() for _ in range(3)]))" if level else "1"
        out = await script(code, {"f": f})
        assert out.error is None, out.error
        return out.value

    assert drive(child(2)) == 9  # 13 scripts, up to 13 live at once


@needs_extra
def test_no_free_worker_is_a_script_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "MAX_LIVE_SCRIPTS", 1)
    monkeypatch.setattr(runtime, "CHECKOUT_TIMEOUT_S", 0.5)
    inner: list[runtime.CodeOutcome] = []

    async def f() -> Any:
        inner.append(await script("1"))
        return 2

    assert play("await f()", {"f": f}).value == 2
    assert "too many scripts" in (inner[0].error or "")


@needs_extra
def test_printed_output_stops_at_the_limit() -> None:
    out = play("print('é' * 100_000)\n1")
    assert out.value == 1 and out.error is None
    kept, note = out.printed.split("\n[")
    assert set(kept) == {"é"} and len(kept.encode()) == runtime.MAX_PRINTED_BYTES and "cut" in note
    out = play("while True: print('x' * 1000)")
    assert "printed" in (out.error or "") and len(out.printed) < runtime.MAX_PRINTED_BYTES + 100


@needs_extra
def test_clock_and_random_repeat_for_the_same_start_and_seed() -> None:
    code = """
        import random, time, datetime
        [time.time(), str(datetime.datetime.now(datetime.timezone.utc)), random.random(), random.randint(0, 10**9)]
    """
    first, again, other = play(code, seed=2**64), play(code, seed=2**64), play(code, seed=8)
    assert first.error is None and first.value == again.value != other.value
    assert isinstance(first.value, list) and first.value[0] == START.timestamp()


@needs_extra
@linux
def test_worker_crash_is_an_error_and_the_next_script_works() -> None:
    async def go() -> tuple[runtime.CodeOutcome, runtime.CodeOutcome]:
        task = asyncio.create_task(script("while True: pass"))
        assert await until(lambda: worker_of(os.getpid()))
        pid = worker_of(os.getpid())
        assert pid
        os.kill(pid, signal.SIGKILL)
        return await task, await script("40 + 2")

    crashed, after = drive(go())
    assert crashed.error and "ran too long" not in crashed.error
    assert after.value == 42


@needs_extra
def test_cancel_cancels_the_waiting_function() -> None:
    log: list[str] = []

    async def go() -> list[str]:
        started: list[int] = []

        async def f() -> Any:
            started.append(1)
            try:
                await asyncio.sleep(SLOW)
            finally:
                await asyncio.sleep(0.05)  # its own clean-up is awaited too
                log.append("ended")

        task = asyncio.create_task(script("import asyncio\nawait asyncio.gather(f(), f())", {"f": f}))
        assert await until(lambda: len(started) == 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return list(log)

    assert drive(go()) == ["ended", "ended"]


@needs_extra
def test_a_script_that_ends_or_fails_leaves_no_function_running() -> None:
    async def go(code: str) -> tuple[list[str], int]:
        log: list[str] = []

        async def f() -> Any:
            log.append("started")
            try:
                await asyncio.sleep(SLOW)
            finally:
                log.append("ended")

        async def g() -> Any:
            await asyncio.sleep(0.2)
            raise ValueError("from a tool")

        out = await script(code, {"f": f, "g": g})
        assert "from a tool" in (out.error or "")
        return log, len(asyncio.all_tasks())

    log, tasks = drive(go("import asyncio\nawait asyncio.gather(f(), g())"))
    assert log == ["started", "ended"] and tasks <= 2  # this test and wait_for


@needs_extra
def test_one_session_closing_does_not_end_the_script_of_another() -> None:
    async def go() -> runtime.CodeOutcome:
        async def f() -> Any:
            await runtime.close_pool()
            return 5

        return await script("await f() + 1", {"f": f}, "async def f() -> int: ...\n")

    assert drive(go()).value == 6


@needs_extra
def test_closing_waits_for_scripts_that_were_just_cancelled() -> None:
    async def go() -> None:
        started = asyncio.Event()

        async def f() -> Any:
            started.set()
            await asyncio.sleep(SLOW)

        task = asyncio.create_task(script("await f()", {"f": f}))
        await started.wait()
        task.cancel()  # as the end of a session does to its subagents, without waiting for them
        await runtime.close_pool()
        assert task.cancelled() and asyncio.get_running_loop() not in runtime._POOLS

    drive(go())


# --- the wrapper around the interpreter ------------------------------------------------------------------


def _wrapper_file() -> Path:
    path = runtime._wrapper()
    assert path.is_relative_to(Path(os.environ["ZIRO_HOME"]).resolve())
    return path


@needs_extra
def test_the_wrapper_is_private_and_repaired() -> None:
    path = _wrapper_file()
    good = path.read_bytes()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700 and stat.S_IMODE(path.stat().st_mode) == 0o500

    async def go() -> list[object]:
        seen = [(await script("1")).value]
        path.unlink()
        path.write_text("#!/bin/sh\nexit 1\n")  # what a tool with write access to this folder could do
        path.chmod(0o500)
        seen.append((await script("2")).value)
        path.unlink()
        path.symlink_to("/bin/false")
        seen.append((await script("3")).value)
        return seen

    assert drive(go()) == [1, 2, 3]
    assert not path.is_symlink() and path.read_bytes() == good
    assert [p.name for p in path.parent.iterdir()] == [path.name]


@needs_extra
@pytest.mark.parametrize("loose", ["folder", "home"])
def test_a_folder_others_can_write_to_turns_the_feature_off(loose: str) -> None:
    folder = _wrapper_file().parent
    (folder if loose == "folder" else folder.parent).chmod(0o777)
    assert not runtime.available()
    assert str(folder if loose == "folder" else folder.parent) in (runtime.unavailable_reason() or "")
    assert play("1").error


@needs_extra
def test_a_linked_folder_is_refused(tmp_path: Path) -> None:
    folder = _wrapper_file().parent
    for file in folder.iterdir():
        file.unlink()
    folder.rmdir()
    folder.symlink_to(tmp_path, target_is_directory=True)
    assert not runtime.available()


@needs_extra
@linux
def test_the_worker_has_no_environment_and_no_open_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CANARY", "CANARY-env")
    seen: dict[str, object] = {}

    async def f() -> Any:
        proc = Path(f"/proc/{worker_of(os.getpid())}")
        seen["environ"] = (proc / "environ").read_bytes()
        seen["files"] = {int(p.name) for p in (proc / "fd").iterdir()}
        return 1

    assert play("await f()", {"f": f}).value == 1
    assert seen == {"environ": b"", "files": {0, 1, 2}}


CHILD = """
import asyncio, sys
from datetime import datetime, timezone
from ziro.code import runtime
runtime.MAX_RUN_S = 600.0
asyncio.run(runtime.run_script("while True: pass", {}, "", started_at=datetime.now(timezone.utc), seed=1))
"""


@needs_extra
@linux
def test_a_busy_worker_dies_with_ziro_and_leaves_no_watcher() -> None:
    home = Path(os.environ["ZIRO_HOME"])
    ziro = subprocess.Popen([sys.executable, "-c", CHILD])

    async def go() -> None:
        assert await until(lambda: worker_of(ziro.pid)), "the script never started"
        worker = worker_of(ziro.pid)
        assert worker
        assert await until(lambda: len(processes(home)) >= 1), "no watcher"
        await asyncio.sleep(2.5)  # some rounds of the watcher: it must not end a worker whose ziro lives
        assert worker_of(ziro.pid) == worker
        ziro.kill()
        ziro.wait()
        try:
            assert await until(lambda: not _alive(worker), 30), "the worker outlived ziro"
        finally:
            if _alive(worker):
                os.kill(worker, signal.SIGKILL)
        assert await until(lambda: not processes(home), 30), "a watcher was left behind"

    try:
        asyncio.run(go())
    finally:
        ziro.kill()
        ziro.wait()


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@needs_extra
@linux
def test_no_process_is_left_after_scripts_end() -> None:
    async def go() -> None:
        outs = await asyncio.gather(*[script("1") for _ in range(4)])
        assert [out.value for out in outs] == [1] * 4
        assert await until(lambda: not processes(), 30), "left behind"

    drive(go())


@needs_extra
@linux
def test_the_watcher_never_touches_a_process_that_took_over_the_id(tmp_path: Path) -> None:
    """Both ziro and the worker are gone before the watcher first looks. One that went by process id alone would
    now kill whoever got the worker's id; this one must end without a kill."""
    script_file = tmp_path / "wrapper"
    script_file.write_text(runtime._wrapper_text("/bin/sleep"))
    script_file.chmod(0o700)
    log = tmp_path / "killed"
    # `kill` is a shell builtin, so shadow it with a function to see whether the watcher ever calls it
    script_file.write_text(script_file.read_text().replace("#!/bin/sh\n", f"#!/bin/sh\nkill() {{ echo \"$@\" >>{log}; }}\n"))
    subprocess.run(["/bin/sh", "-c", '"$0" 0.3 &', str(script_file)], check=True)  # this sh is "ziro": it ends at once
    time.sleep(3)
    assert not log.exists()
    left = [p for p in Path("/proc").iterdir() if p.name.isdigit() and str(script_file).encode() in _cmdline(p)]
    assert not left


def _cmdline(proc: Path) -> bytes:
    try:
        return (proc / "cmdline").read_bytes()
    except OSError:
        return b""
