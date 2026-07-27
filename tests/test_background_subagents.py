"""Background subagents (detached run + poll). See
docs/superpowers/plans/2026-07-24-background-subagents.md."""

from __future__ import annotations

import asyncio
import logging
import re

import pytest
from loguru import logger as _loguru_logger

import ziro.subagents.orchestrator as orch
from ziro.subagents.models import SpawnPolicy, SubagentRunResult


@pytest.fixture
def caplog(caplog):
    """Bridge loguru -> pytest's caplog (mirrors tests/test_mcp_client.py). The
    orchestrator logs via loguru, which does not propagate to stdlib logging on
    its own, so without this sink caplog.text stays empty."""

    class _PropagateHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            logging.getLogger(record.name).handle(record)

    sink_id = _loguru_logger.add(_PropagateHandler(), level=0, format="{message}")
    try:
        yield caplog
    finally:
        _loguru_logger.remove(sink_id)


# --------------------------------------------------------------------------- #
# Task 1 — policy fields
# --------------------------------------------------------------------------- #
def test_spawn_policy_background_defaults():
    p = SpawnPolicy()
    assert p.background == "auto"
    assert p.max_background == 4


# --------------------------------------------------------------------------- #
# Task 2 — detached runner + _SUB_BG registry
# --------------------------------------------------------------------------- #
def _fake_run(summary: str = "done", status: str = "completed"):
    async def fake_run(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.05)
        return SubagentRunResult(
            run_id="r1", agent_id=agent_id, status=status, summary=summary
        )

    return fake_run


def test_background_run_completes_and_is_readable(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run())

    async def go():
        h = orch.start_background_subagent(
            "scout", "find X",
            state={}, config={"configurable": {"thread_id": "t1"}},
            spawn_ctx=None, policy=SpawnPolicy(background="always"),
        )
        st, res = orch.read_background_subagent("t1", h)
        assert st == "running" and res is None
        for _ in range(40):
            st, res = orch.read_background_subagent("t1", h)
            if st == "completed":
                break
            await asyncio.sleep(0.02)
        orch.close_subagent_bg("t1")
        return h, st, res

    h, st, res = asyncio.run(go())
    assert h == "sub_1" and st == "completed" and res.summary == "done"


def test_close_subagent_bg_cancels_a_live_run(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(30)
        return SubagentRunResult(run_id="r", agent_id=agent_id, status="completed", summary="x")

    monkeypatch.setattr(orch, "run_subagent", slow)

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "t2"}},
            spawn_ctx=None, policy=SpawnPolicy(background="always"),
        )
        orch.close_subagent_bg("t2")
        # handle gone after reap
        st, res = orch.read_background_subagent("t2", h)
        return st

    st = asyncio.run(go())
    assert st == "unknown"


def test_read_unknown_subagent_bg_handle():
    st, res = orch.read_background_subagent("nope", "sub_9")
    assert st == "unknown" and res is None


# --------------------------------------------------------------------------- #
# Task 3 — bg tools registered only when enable_background
# --------------------------------------------------------------------------- #
from ziro.subagents.tool import make_subagent_tools  # noqa: E402

_BG_NAMES = {"spawn_subagent_bg", "read_subagent_bg", "kill_subagent_bg"}


def test_bg_tools_registered_only_when_enabled():
    on = {t.name for t in make_subagent_tools(None, SpawnPolicy(background="always"))}
    off = {t.name for t in make_subagent_tools(None, SpawnPolicy(background="never"))}
    assert _BG_NAMES <= on
    assert not (_BG_NAMES & off)
    assert "spawn_subagent" in off  # the original three always present


async def _call(tool, args, tid, interactive=True, state=None):
    # Call the raw coroutine directly: InjectedState/InjectedToolArg are filled by
    # the graph ToolNode in production, not by a bare ainvoke, so a unit test passes
    # state + config explicitly.
    cfg = {"configurable": {"thread_id": tid, "interactive": interactive}}
    kw = dict(args)
    if state is not None:
        kw["state"] = state
    return await tool.coroutine(config=cfg, **kw)


def _bg_tools(policy):
    tools = {t.name: t for t in make_subagent_tools(None, policy)}
    return tools["spawn_subagent_bg"], tools["read_subagent_bg"], tools["kill_subagent_bg"]


def _patch_run(monkeypatch, fake):
    # start_background_subagent resolves run_subagent from the orchestrator module;
    # the headless fallback calls the name imported into tool.py. Patch both.
    monkeypatch.setattr(orch, "run_subagent", fake)
    monkeypatch.setattr("ziro.subagents.tool.run_subagent", fake)


def test_spawn_bg_detached_returns_handle(monkeypatch):
    _patch_run(monkeypatch, _fake_run("scouted"))
    pol = SpawnPolicy(background="always")
    spawn_bg, read_bg, kill_bg = _bg_tools(pol)

    async def go():
        started = await _call(spawn_bg, {"agent_id": "scout", "task": "go"}, "tb1", state={})
        handle = re.search(r"sub_\d+", started).group()
        # detached: registry has a live entry immediately
        assert orch.read_background_subagent("tb1", "sub_1")[0] in ("running", "completed")
        for _ in range(40):
            out = await _call(read_bg, {"handle": handle}, "tb1")
            if "scouted" in out:  # summary appears once the render lands (done)
                break
            await asyncio.sleep(0.02)
        orch.close_subagent_bg("tb1")
        return handle, out

    handle, out = asyncio.run(go())
    assert handle == "sub_1"
    # completed render is "[subagent scout → run_id]\n<summary>" (arrow = success).
    assert "scouted" in out and "→" in out


# --------------------------------------------------------------------------- #
# Task 4 — teardown reaps detached runs (beside the bash-session reap)
# --------------------------------------------------------------------------- #
def test_new_thread_reaps_background_subagents(monkeypatch):
    """TurnRunner.new_thread() must cancel detached runs for the OLD thread —
    mirrors the close_bash_session reap. Uses a fake recorder so this stays a
    torch-free unit test (no engine build)."""
    import types

    from ziro.runtime import runner as runner_mod

    reaped: list[str] = []
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.close_subagent_bg", reaped.append
    )
    monkeypatch.setattr("ziro.tools.shell.close_bash_session", lambda tid: None)

    # A minimal stand-in with just what _close_bash_session + new_thread touch.
    fake = types.SimpleNamespace(
        thread_id="old-thread",
        _build_config=lambda: {},
    )
    runner_mod.TurnRunner._close_bash_session(fake)
    assert reaped == ["old-thread"]


# --------------------------------------------------------------------------- #
# Task 6 — on_subagent_done completion sink
# --------------------------------------------------------------------------- #
def test_on_done_sink_fires_on_completion(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("res", status="completed"))
    seen: list[tuple] = []

    async def go():
        orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "td1"}},
            spawn_ctx=None, policy=SpawnPolicy(background="always"),
            on_done=lambda rid, aid, st: seen.append((aid, st)),
        )
        for _ in range(40):
            if seen:
                break
            await asyncio.sleep(0.02)
        orch.close_subagent_bg("td1")

    asyncio.run(go())
    assert seen and seen[0][1] == "completed"


def test_spawn_context_carries_on_subagent_done():
    from ziro.subagents.orchestrator import SpawnContext

    ctx = SpawnContext(llm=None, store=None, checkpointer=None, registry=None)
    assert ctx.on_subagent_done is None  # default = poll-only


# --------------------------------------------------------------------------- #
# Task 5 — headless (interactive=False) falls back to blocking, nothing detached
# --------------------------------------------------------------------------- #
def test_spawn_bg_headless_runs_inline(monkeypatch):
    _patch_run(monkeypatch, _fake_run("inline-result"))
    spawn_bg, _, _ = _bg_tools(SpawnPolicy(background="always"))

    out = asyncio.run(
        _call(spawn_bg, {"agent_id": "scout", "task": "go"}, "th1", interactive=False, state={})
    )
    # Blocking fallback → the rendered completed result, not a handle.
    assert "inline-result" in out
    assert "sub_" not in out
    # Nothing was detached for this thread.
    assert orch._SUB_BG.get("th1") in (None, {})


# --------------------------------------------------------------------------- #
# Inline-awaited children (spec 2026-07-27)
# --------------------------------------------------------------------------- #
def test_wait_returns_after_completion(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("inline-done"))

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w1"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
        )
        bg = orch.get_background_subagent("w1", h)
        await bg.wait()
        status, result = bg.status, bg.result
        orch.drop_background_subagent("w1", h)
        return status, result, orch.get_background_subagent("w1", h)

    status, result, gone = asyncio.run(go())
    assert status == "completed" and result.summary == "inline-done"
    assert gone is None


def test_wait_survives_caller_timeout(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.5)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="late"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w2"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
        )
        bg = orch.get_background_subagent("w2", h)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(bg.wait(), 0.05)
        alive = bg.status == "running"
        await bg.wait()
        orch.close_subagent_bg("w2")
        return alive, bg.status, bg.result

    alive, status, result = asyncio.run(go())
    assert alive is True
    assert status == "completed" and result.summary == "late"


def test_inline_child_does_not_count_against_max_background(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.5)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)

    async def go():
        orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w3"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
        )
        inline_count = orch.count_background_subagents("w3")
        orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w3"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=True,
        )
        both = orch.count_background_subagents("w3")
        orch.close_subagent_bg("w3")
        return inline_count, both

    inline_count, both = asyncio.run(go())
    assert inline_count == 0, "an inline child must not consume the bg budget"
    assert both == 1


def test_gate_parallel_holds_queued_children_out_of_the_running_count(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.4)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)

    async def go():
        policy = SpawnPolicy(max_parallel=2, max_background=4)
        for _ in range(5):
            orch.start_background_subagent(
                "scout", "t", state={},
                config={"configurable": {"thread_id": "w4"}},
                spawn_ctx=None, policy=policy, detached=True, gate_parallel=True,
            )
        await asyncio.sleep(0.05)  # let the first batch acquire the semaphore
        running = orch.count_background_subagents("w4")
        orch.close_subagent_bg("w4")
        return running

    running = asyncio.run(go())
    assert running == 2, "queued children must not count as running"


def test_thread_sem_ignores_a_later_conflicting_size(caplog):
    """A thread that switches agents mid-conversation can bring a different
    subagent_policy.max_parallel. The semaphore must never be rebuilt (a live
    fan-out may hold permits on it): the second size is only logged, never
    honored."""
    orch._SUB_SEM.pop("w5", None)
    try:
        with caplog.at_level(logging.WARNING, logger="ziro.subagents.orchestrator"):
            first = orch._thread_sem("w5", 2)
            second = orch._thread_sem("w5", 5)
        assert second is first
        assert first._value == 2  # original capacity, not the requested 5
        assert "w5" in caplog.text and "2" in caplog.text and "5" in caplog.text
    finally:
        orch._SUB_SEM.pop("w5", None)
