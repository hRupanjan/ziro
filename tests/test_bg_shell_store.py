"""Durable bg-shell registry (per-handle meta files) + persistence wiring. See
docs/superpowers/plans/2026-07-24-durable-background-shells.md (Task 4)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from ziro.tools import bg_shell_store
from ziro.tools.shell import close_bash_session, make_shell_tool
from ziro.tools.shell_models import ShellConfig

_HAS_BASH = __import__("shutil").which("bash") is not None


@pytest.fixture(autouse=True)
def _private_temp(tmp_path: Path, monkeypatch):
    # the scratch root lives under <temp>: never write into the developer's real one
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))


# --------------------------------------------------------------------------- #
# The file registry
# --------------------------------------------------------------------------- #
def test_record_roundtrip_and_delete(tmp_path):
    rec = {"handle": "bg_1", "pid": 42, "status": "running"}
    bg_shell_store.write_record(tmp_path, rec)
    got = bg_shell_store.read_records(tmp_path)
    assert got == [rec]
    bg_shell_store.delete_record(tmp_path, "bg_1")
    assert bg_shell_store.read_records(tmp_path) == []


def test_read_records_skips_malformed(tmp_path):
    bg_shell_store.write_record(tmp_path, {"handle": "bg_1", "pid": 1})
    (tmp_path / "bg_2.meta.json").write_text("{not json", encoding="utf-8")
    recs = bg_shell_store.read_records(tmp_path)
    assert len(recs) == 1 and recs[0]["handle"] == "bg_1"


def test_read_records_missing_dir(tmp_path):
    assert bg_shell_store.read_records(tmp_path / "nope") == []


# --------------------------------------------------------------------------- #
# Persistence wiring through run_shell(background=True)
# --------------------------------------------------------------------------- #
def _bg_tools(cfg):
    tools = {t.name: t for t in make_shell_tool(cfg)}
    return tools["run_shell"], tools["read_shell"]


async def _invoke(tool, args, tid, interactive=True):
    """``interactive`` defaults True, matching ``TurnRunner``'s own default, so
    these tests exercise the normal (TUI) session and escalation still returns
    a handle rather than killing on timeout."""
    msg = await tool.ainvoke(
        {"type": "tool_call", "name": tool.name, "id": "x", "args": args},
        config={"configurable": {"thread_id": tid, "interactive": interactive}},
    )
    return msg.content if hasattr(msg, "content") else str(msg)


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_spawn_persists_record_then_updates_on_exit():
    from ziro.core.paths import resolve_scratch_dir

    cfg = ShellConfig(enabled=True, interpreter="bash", persist_background=True)
    run_bg, read_bg = _bg_tools(cfg)
    tid = "bg-store-1"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"

    async def _go():
        started = await _invoke(
            run_bg, {"command": "echo HI", "background": True}, tid
        )
        handle = started.split("'")[1]
        # A record exists immediately, carrying pid + create_time (reuse guard).
        recs = bg_shell_store.read_records(bg_dir)
        assert len(recs) == 1
        assert recs[0]["handle"] == handle
        assert recs[0]["pid"] > 0
        assert recs[0]["create_time"] is not None
        # Poll to exit → record flips to finished with an exit code.
        for _ in range(60):
            if "finished" in await _invoke(read_bg, {"handle": handle}, tid):
                break
            await asyncio.sleep(0.05)
        for _ in range(20):
            recs = bg_shell_store.read_records(bg_dir)
            if recs and recs[0]["status"] == "finished":
                break
            await asyncio.sleep(0.05)
        return recs

    try:
        recs = asyncio.run(_go())
    finally:
        close_bash_session(tid)
    assert recs[0]["status"] == "finished"
    assert recs[0]["exit_code"] == 0


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_no_record_when_persist_off():
    from ziro.core.paths import resolve_scratch_dir

    cfg = ShellConfig(enabled=True, interpreter="bash", persist_background=False)
    run_bg, read_bg = _bg_tools(cfg)
    tid = "bg-store-off"

    async def _go():
        started = await _invoke(
            run_bg, {"command": "echo HI", "background": True}, tid
        )
        handle = started.split("'")[1]
        for _ in range(40):
            if "finished" in await _invoke(read_bg, {"handle": handle}, tid):
                break
            await asyncio.sleep(0.05)
        close_bash_session(tid)

    asyncio.run(_go())
    assert bg_shell_store.read_records(resolve_scratch_dir(tid, None) / "bg") == []


# --------------------------------------------------------------------------- #
# Register-at-birth persists a meta record for EVERY run, not just a detached
# one; durability must still apply only to a run that actually detached
# (spec 2026-07-27, review finding 1).
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_foreground_completion_purges_persist_record_and_files():
    """A run that completes inline (never detaches) must leave no durable trace:
    its meta record and its .out/.err files are purged once run_shell returns."""
    from ziro.core.paths import resolve_scratch_dir

    cfg = ShellConfig(enabled=True, interpreter="bash", persist_background=True)
    tools = {t.name: t for t in make_shell_tool(cfg)}
    run_shell = tools["run_shell"]
    tid = "bg-store-foreground"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"

    async def _go():
        return await _invoke(run_shell, {"command": "echo HI"}, tid)

    try:
        out = asyncio.run(_go())
    finally:
        close_bash_session(tid)
    assert "exit_code=0" in out
    assert bg_shell_store.read_records(bg_dir) == []
    assert list(bg_dir.glob("*.out")) == []
    assert list(bg_dir.glob("*.err")) == []


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_escalation_keeps_persist_record():
    """A run that times out and escalates to a handle DID become a background
    run, so unlike the foreground-completion case above its record must survive."""
    from ziro.core.paths import resolve_scratch_dir

    cfg = ShellConfig(
        enabled=True, interpreter="bash", persist_background=True, timeout_s=0.3
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}
    run_shell, kill_shell = tools["run_shell"], tools["kill_shell"]
    tid = "bg-store-escalate"
    bg_dir = resolve_scratch_dir(tid, None) / "bg"

    async def _go():
        out = await _invoke(run_shell, {"command": "sleep 5"}, tid)
        handle = out.split("'")[1]
        recs = bg_shell_store.read_records(bg_dir)
        await _invoke(kill_shell, {"handle": handle}, tid)  # avoid an orphan sleep
        return out, recs

    try:
        out, recs = asyncio.run(_go())
    finally:
        close_bash_session(tid)
    assert "still running" in out
    assert len(recs) == 1
