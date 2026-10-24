"""Durable bg-shell startup recovery + reattach. See
docs/superpowers/plans/2026-07-24-durable-background-shells.md (Tasks 5-6)."""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from ziro.core.paths import resolve_scratch_dir
from ziro.tools import bg_shell_store
from ziro.tools.procinfo import is_alive, kill_tree, proc_identity
from ziro.tools.shell import (
    _BG,
    close_bash_session,
    make_shell_tool,
    recover_bg_shells,
)
from ziro.tools.shell_models import ShellConfig


def _read_bg(cfg):
    return {t.name: t for t in make_shell_tool(cfg)}["read_shell"]


async def _invoke(tool, args, tid):
    msg = await tool.ainvoke(
        {"type": "tool_call", "name": tool.name, "id": "x", "args": args},
        config={"configurable": {"thread_id": tid}},
    )
    return msg.content if hasattr(msg, "content") else str(msg)


def _spawn_sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])


def types_ns(*, persist, pid, closed, detached=False):
    """A minimal fake BackgroundShell for the teardown test: records close() calls."""
    class _Fake:
        def __init__(self):
            self.persist = persist
            self.pid = pid
            self.closed = closed
            self.detached = detached

        def close(self):
            self.closed.append("close")

    return _Fake()


def _seed(bg_dir, handle, pid, create_time, cmdline, *, out_text=""):
    bg_dir.mkdir(parents=True, exist_ok=True)
    out = bg_dir / f"{handle}.out"
    out.write_text(out_text, encoding="utf-8")
    bg_shell_store.write_record(bg_dir, {
        "handle": handle, "pid": pid, "create_time": create_time, "cmdline": cmdline,
        "command": "sleep 30", "out_file": str(out),
        "err_file": str(bg_dir / f"{handle}.err"), "status": "running", "exit_code": None,
    })
    return out


def test_recover_adopts_live_and_reattaches_output():
    """A record whose PID is still alive (same process) is adopted; read_shell
    then tails its output file — the 'query a shell from a dead session' behavior."""
    tid = "bg-recover-live"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"
    child = _spawn_sleeper()
    try:
        ident = proc_identity(child.pid)
        _seed(bg_dir, "bg_1", child.pid, ident["create_time"], ident["cmdline"],
              out_text="RECOVERED OUTPUT\n")
        _BG.pop(tid, None)  # simulate a fresh process: registry empty
        n = recover_bg_shells(tid, None)
        assert n == 1
        got = asyncio.run(_invoke(_read_bg(ShellConfig(enabled=True)), {"handle": "bg_1"}, tid))
        assert "running" in got and "RECOVERED OUTPUT" in got
    finally:
        kill_tree(child.pid)
        child.wait(timeout=20)
        close_bash_session(tid)


def test_recover_drops_dead_pid():
    tid = "bg-recover-dead"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"
    child = _spawn_sleeper()
    ident = proc_identity(child.pid)
    kill_tree(child.pid)
    child.wait(timeout=20)
    _seed(bg_dir, "bg_1", child.pid, ident["create_time"], ident["cmdline"])
    _BG.pop(tid, None)
    n = recover_bg_shells(tid, None)
    assert n == 0
    assert bg_shell_store.read_records(bg_dir) == []  # dead record finalized
    close_bash_session(tid)


def test_recover_pid_reuse_guard_drops_and_never_kills():
    """A live PID whose stored start-time does NOT match (the PID was reused for an
    unrelated process) is dropped and — critically — never killed."""
    tid = "bg-recover-reuse"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"
    victim = _spawn_sleeper()  # stands in for "unrelated process that reused the PID"
    try:
        ident = proc_identity(victim.pid)
        # stored create_time is stale ⇒ mismatch ⇒ reuse guard trips
        _seed(bg_dir, "bg_1", victim.pid, ident["create_time"] + 9999.0, ident["cmdline"])
        _BG.pop(tid, None)
        n = recover_bg_shells(tid, None)
        assert n == 0
        assert bg_shell_store.read_records(bg_dir) == []
        assert is_alive(victim.pid) is True  # the unrelated process was NOT killed
    finally:
        kill_tree(victim.pid)
        victim.wait(timeout=20)
        close_bash_session(tid)


def test_turnrunner_recover_hook_gated_on_persist():
    """TurnRunner._recover_bg_shells adopts when persist_background is on, and is a
    no-op when off — without standing up a full engine."""
    import types

    from ziro.runtime import runner as R

    tid = "tr-recover-1"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"
    child = _spawn_sleeper()
    try:
        ident = proc_identity(child.pid)
        _seed(bg_dir, "bg_1", child.pid, ident["create_time"], ident["cmdline"], out_text="X\n")

        def _stub(persist: bool):
            cfg = types.SimpleNamespace(persist_background=persist, bg_shell_ttl_hours=24)
            prof = types.SimpleNamespace(load_shell_config=lambda: cfg)
            return types.SimpleNamespace(thread_id=tid, profile=prof)

        _BG.pop(tid, None)
        R.TurnRunner._recover_bg_shells(_stub(persist=False))
        assert tid not in _BG  # off ⇒ nothing recovered

        R.TurnRunner._recover_bg_shells(_stub(persist=True))
        assert "bg_1" in _BG.get(tid, {})
    finally:
        kill_tree(child.pid)
        child.wait(timeout=20)
        close_bash_session(tid)


def test_persist_shell_survives_teardown_non_persist_killed():
    """close_bash_session leaves a persist-marked shell running (so a restart can
    reattach) only when it actually detached; a non-persist one is still killed."""
    from ziro.tools.shell import _BG

    tid = "bg-teardown"
    persist_child = _spawn_sleeper()
    plain_child = _spawn_sleeper()
    try:
        # Fake registry entries: one persist+detached (survives), one not (killed).
        persisted = types_ns(
            persist=True, pid=persist_child.pid, closed=[], detached=True
        )
        plain = types_ns(persist=False, pid=plain_child.pid, closed=[])
        _BG[tid] = {"bg_1": persisted, "bg_2": plain}
        close_bash_session(tid)
        assert persisted.closed == []        # persist+detached shell NOT closed/killed
        assert plain.closed == ["close"]     # non-persist WAS closed
        assert is_alive(persist_child.pid) is True   # still running
    finally:
        kill_tree(persist_child.pid); persist_child.wait(timeout=20)
        kill_tree(plain_child.pid); plain_child.wait(timeout=20)


def test_persist_shell_not_detached_is_still_killed_on_teardown():
    """The bug this guards against: register-at-birth persists a meta record for
    every run, detached or not. close_bash_session must not let a merely
    persist-marked, still-foreground (never detached) run survive teardown."""
    from ziro.tools.shell import _BG

    tid = "bg-teardown-foreground"
    child = _spawn_sleeper()
    try:
        foreground = types_ns(persist=True, pid=child.pid, closed=[], detached=False)
        _BG[tid] = {"bg_1": foreground}
        close_bash_session(tid)
        assert foreground.closed == ["close"]  # persist but never detached: killed
    finally:
        kill_tree(child.pid); child.wait(timeout=20)


def test_ttl_gc_drops_expired_finished_record():
    tid = "bg-ttl"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"
    bg_dir.mkdir(parents=True, exist_ok=True)
    out = bg_dir / "bg_1.out"
    out.write_text("old\n", encoding="utf-8")
    bg_shell_store.write_record(bg_dir, {
        "handle": "bg_1", "pid": 999999999, "create_time": 1.0, "cmdline": [],
        "command": "x", "out_file": str(out), "err_file": str(bg_dir / "bg_1.err"),
        "status": "finished", "exit_code": 0, "started_at": 1.0,  # ancient
    })
    _BG.pop(tid, None)
    n = recover_bg_shells(tid, None, ttl_hours=24)
    assert n == 0
    assert bg_shell_store.read_records(bg_dir) == []
    assert not out.exists()  # its files GC'd too
    close_bash_session(tid)


def test_recover_keeps_seq_ahead():
    """After recovering bg_3, a new spawn must not reuse bg_1..bg_3."""
    from ziro.tools.shell import _next_bg_handle

    tid = "bg-recover-seq"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"
    child = _spawn_sleeper()
    try:
        ident = proc_identity(child.pid)
        _seed(bg_dir, "bg_3", child.pid, ident["create_time"], ident["cmdline"])
        _BG.pop(tid, None)
        recover_bg_shells(tid, None)
        assert _next_bg_handle(tid) == "bg_4"
    finally:
        kill_tree(child.pid)
        child.wait(timeout=20)
        close_bash_session(tid)
