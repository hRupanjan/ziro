"""#177: a signal that lands between a spawn and ``track`` leaves no child behind."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn

import pytest

from tests.test_integration_fix_processes import _wait_gone
from ziro.core import proctree

_POSIX_SIGNALS = ["SIGHUP", "SIGTERM"]
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX signals")

# holds 0.8 s between the spawn and ``track``, and prints the child's pid at the start of the hold
_HELPER = textwrap.dedent("""
    import signal, sys, threading, time
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    from ziro.core import proctree
    from ziro.hooks import cc
    from ziro.lsp.process import install_process_hooks

    install_process_hooks()
    real = proctree.track

    def slow(proc):
        print(proc.pid, flush=True)
        time.sleep(0.8)
        return real(proc)

    proctree.track = slow

    def go():
        cc.run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], b"", env=None, cwd=None, timeout=40)

    if sys.argv[1] == "worker":
        threading.Thread(target=go, daemon=True).start()
        time.sleep(30)
    else:
        go()
""")


@pytest.fixture(autouse=True)
def _fresh_session() -> Iterator[None]:
    proctree.reset_cancel()
    yield
    proctree.reset_cancel()


def _signal_mid_spawn(where: str, name: str) -> None:
    signum = getattr(signal, name)
    helper = subprocess.Popen([sys.executable, "-c", _HELPER, where], stdout=subprocess.PIPE, text=True)
    assert helper.stdout is not None
    pid = 0
    try:
        pid = int(helper.stdout.readline())
        helper.send_signal(signum)
        assert helper.wait(timeout=20) == -signum
        assert _wait_gone(pid), "the child outlived the signal"
    finally:
        helper.kill()
        helper.wait()
        if pid and not _wait_gone(pid, 0):
            os.kill(pid, getattr(signal, "SIGKILL"))


@posix_only
@pytest.mark.parametrize("name", _POSIX_SIGNALS)
def test_signal_in_main_thread_mid_spawn_leaves_no_child(name):
    _signal_mid_spawn("main", name)


@posix_only
@pytest.mark.parametrize("name", _POSIX_SIGNALS)
def test_signal_with_worker_mid_spawn_leaves_no_child(name):
    _signal_mid_spawn("worker", name)


# --- every listed spawn site is inside spawning() ----------------------------------------------------------


class _Spawned(Exception):
    pass


def _guarded(seen: list[bool]) -> Callable[..., NoReturn]:
    def spawn(*args: object, **kwargs: object) -> NoReturn:
        seen.append(threading.get_ident() in proctree._SPAWNING)
        raise _Spawned

    return spawn


def _fetch_command() -> None:
    from ziro.plugins import fetchers

    fetchers._run_bounded(["x"], cwd=None, timeout=1)


def _git() -> None:
    from ziro.plugins import fetchers

    fetchers.run_git(["status"])


def _hook() -> None:
    from ziro.hooks import cc

    cc.run_bounded(["x"], b"", env=None, cwd=None, timeout=1)


def _node_deps() -> None:
    from ziro.plugins import node_deps

    node_deps._run_manager("x", (), Path.cwd(), {})


def _srt_probe() -> None:
    from ziro.sandbox.backends import srt

    srt._run_probe(["x"], cwd=".", env={}, timeout=1)


def _headers_helper() -> None:
    from ziro.tools import mcp_client

    asyncio.run(mcp_client._run_in_own_group(["x"], None, {}))


@pytest.mark.parametrize("site,target", [
    (_fetch_command, "subprocess.Popen"),
    (_git, "subprocess.Popen"),
    (_hook, "subprocess.Popen"),
    (_node_deps, "subprocess.Popen"),
    (_srt_probe, "subprocess.Popen"),
    (_headers_helper, "asyncio.create_subprocess_exec"),
], ids=["fetch-command", "git", "hook", "node-deps", "srt-probe", "headers-helper"])
def test_every_spawn_site_is_guarded(monkeypatch, site, target):
    seen: list[bool] = []
    monkeypatch.setattr(target, _guarded(seen))
    with pytest.raises(_Spawned):
        site()
    assert seen == [True]
    assert not proctree._SPAWNING


def test_monitor_spawn_is_guarded(monkeypatch, tmp_path):
    from ziro.plugins import monitors

    seen: list[bool] = []

    async def spawn(*args: object, **kwargs: object) -> object:
        _guarded(seen)()

    monkeypatch.setattr("ziro.tools.shell.spawn_with_config", spawn)
    monkeypatch.setattr(monitors, "_monitor_env", lambda *a: {})
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    with pytest.raises(_Spawned):
        asyncio.run(monitors._spawn_monitor(
            "t1", SimpleNamespace(), tmp_path, SimpleNamespace(), tmp_path, handle="m1", command="x"))  # type: ignore[arg-type]
    assert seen == [True]
    assert not proctree._SPAWNING


def test_language_server_spawn_is_guarded(monkeypatch, tmp_path):
    from ziro.lsp import server

    seen: list[bool] = []

    async def spawn(*args: object) -> object:
        _guarded(seen)()

    monkeypatch.setattr(server, "_spawn", spawn)
    monkeypatch.setattr(server, "verify_spec_at_spawn", lambda *a, **k: "")
    monkeypatch.setattr(server, "spawn_env", lambda spec: {})
    spec = SimpleNamespace(missing=False, command="x", argv=("x",), workspace=tmp_path,
                           config=SimpleNamespace(), label="x")
    lsp = server.LspServer(spec, budget=SimpleNamespace(left=1))  # type: ignore[arg-type]
    with pytest.raises(_Spawned):
        asyncio.run(lsp._boot())
    assert seen == [True]
    assert not proctree._SPAWNING


def test_probe_fails_when_the_session_is_over(monkeypatch):
    from ziro.sandbox.backends import srt

    monkeypatch.setattr(srt, "track", lambda proc: False)
    done = srt._run_probe([sys.executable, "-c", ""], cwd=".", env=dict(os.environ), timeout=20)
    assert done.returncode != 0


# --- the helpers ---------------------------------------------------------------------------------------------


@pytest.fixture()
def raised(monkeypatch) -> list[int]:
    got: list[int] = []
    monkeypatch.setattr(signal, "raise_signal", got.append)
    return got


def test_signal_is_not_deferred_outside_a_spawn(raised):
    assert not proctree.defer_signal(signal.SIGTERM)
    assert raised == []


def test_nested_spawning_redelivers_once(raised):
    with proctree.spawning():
        with proctree.spawning():
            assert proctree.defer_signal(signal.SIGTERM)
            assert proctree.defer_signal(signal.SIGTERM)
        assert raised == []
    assert raised == [signal.SIGTERM]


def test_signal_between_exit_and_check_is_not_lost(monkeypatch, raised):
    """A signal that arrives as the count drops is either deferred and re-sent, or handled at once."""
    deferred: list[bool] = []

    class Lock:
        def __enter__(self) -> None:
            pass

        def __exit__(self, *exc: object) -> None:  # the handler runs right as the count is released
            deferred.append(proctree.defer_signal(signal.SIGTERM))

    with proctree.spawning():
        monkeypatch.setattr(proctree, "_LOCK", Lock())
    assert deferred == [False] and raised == []


@posix_only
def test_deferred_signal_redelivered_when_spawn_fails():
    code = textwrap.dedent("""
        import os, signal
        from ziro.core import proctree
        from ziro.lsp.process import install_process_hooks
        install_process_hooks()
        try:
            with proctree.spawning():
                os.kill(os.getpid(), signal.SIGTERM)
                print("deferred", flush=True)
                raise OSError("no such program")
        except OSError:
            print("survived", flush=True)
    """)
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert done.stdout.split() == ["deferred"]
    assert done.returncode == -signal.SIGTERM


def test_handler_wait_is_bounded():
    inside, release = threading.Event(), threading.Event()

    def stuck() -> None:
        with proctree.spawning():
            inside.set()
            release.wait(30)

    worker = threading.Thread(target=stuck, daemon=True)
    worker.start()
    assert inside.wait(5)
    try:
        started = time.monotonic()
        proctree.cancel_session()
        assert time.monotonic() - started < 5
    finally:
        release.set()
        worker.join(5)
