"""Durable bg-shell registry (per-handle meta files) + persistence wiring. See
docs/superpowers/plans/2026-07-24-durable-background-shells.md (Task 4)."""

from __future__ import annotations

import asyncio

import pytest

from ziro.tools import bg_shell_store
from ziro.tools.shell import close_bash_session, make_shell_tool
from ziro.tools.shell_models import ShellConfig

_HAS_BASH = __import__("shutil").which("bash") is not None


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


async def _invoke(tool, args, tid):
    msg = await tool.ainvoke(
        {"type": "tool_call", "name": tool.name, "id": "x", "args": args},
        config={"configurable": {"thread_id": tid}},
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
