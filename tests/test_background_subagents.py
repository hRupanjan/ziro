"""Background subagents (detached run + poll). See
docs/superpowers/plans/2026-07-24-background-subagents.md."""

from __future__ import annotations

import asyncio
import logging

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
# Task 3 (superseded by Task 5's collapse: see the bottom of this file for the
# five-tool surface tests. The old six-tool split with the `_bg` suffix and its
# `enable_background` gate are gone; `make_subagent_tools` is imported below.)
# --------------------------------------------------------------------------- #
from ziro.subagents.tool import make_subagent_tools  # noqa: E402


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


def test_on_done_does_not_fire_for_a_foreground_spawn(monkeypatch):
    """Review finding: on_done fired unconditionally in _finish, so a
    foreground (never-detached) child triggered the TUI's 'background
    subagent finished' notice for a result already in the transcript, and
    both of the notice's suggested follow-ups failed (the handle was
    dropped, and the notice's run_id is not the transcript store key)."""
    monkeypatch.setattr(orch, "run_subagent", _fake_run("fg-result"))
    seen: list[tuple] = []

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "td2"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
            on_done=lambda rid, aid, st: seen.append((aid, st)),
        )
        bg = orch.get_background_subagent("td2", h)
        await bg.wait()
        orch.drop_background_subagent("td2", h)

    asyncio.run(go())
    assert seen == [], "on_done must not fire for a run that never detached"


def test_on_done_fires_for_a_run_escalated_from_foreground(monkeypatch):
    """An inline wait that times out and escalates (bg.detached flips True
    mid-flight) must still notify: _finish reads the flag at completion
    time, which is after the escalation already happened."""
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.1)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="late"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)
    seen: list[tuple] = []

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "td3"}},
            spawn_ctx=None, policy=SpawnPolicy(), detached=False,
            on_done=lambda rid, aid, st: seen.append((aid, st)),
        )
        bg = orch.get_background_subagent("td3", h)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(bg.wait(), 0.02)
        bg.detached = True  # simulate the tool's timeout escalation
        await bg.wait()
        orch.close_subagent_bg("td3")

    asyncio.run(go())
    assert seen and seen[0][1] == "completed"


# --------------------------------------------------------------------------- #
# Headless (interactive=False) always blocks: superseded by
# test_headless_never_detaches at the bottom of this file, which exercises the
# collapsed spawn_subagent tool directly instead of the deleted spawn_subagent_bg.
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


# --------------------------------------------------------------------------- #
# Collapsed subagent tool surface (spec 2026-07-27)
# --------------------------------------------------------------------------- #
def _sub_tools(policy):
    from ziro.subagents.tool import make_subagent_tools

    return {t.name: t for t in make_subagent_tools(None, policy)}


def _text(msg):
    """Pull the ToolMessage text out of a Command update or a plain string."""
    if isinstance(msg, str):
        return msg
    updates = getattr(msg, "update", None) or {}
    messages = updates.get("messages") or []
    return messages[0].content if messages else str(msg)


async def _call(tool, args, tid, interactive=True):
    return await tool.ainvoke(
        {"type": "tool_call", "name": tool.name, "id": "x", "args": args},
        config={"configurable": {"thread_id": tid, "interactive": interactive}},
    )


def test_subagent_tool_surface_is_five_tools():
    names = set(_sub_tools(SpawnPolicy(allowed_children=["scout"])))
    assert names == {
        "spawn_subagent", "dispatch_subagents", "get_subagent_transcript",
        "read_subagent", "kill_subagent",
    }


def test_read_subagent_wait_returns_result_in_one_call(monkeypatch):
    # Harness eval: a parent polled read_subagent until it ran out of steps.
    # wait_s blocks until the child finishes; a bare read points at wait_s.
    monkeypatch.setattr(orch, "run_subagent", _fake_run("waited-result"))
    tools = _sub_tools(SpawnPolicy(allowed_children=["scout"]))

    async def go():
        h = orch.start_background_subagent(
            "scout", "t", state={}, config={"configurable": {"thread_id": "w1"}},
            spawn_ctx=None, policy=SpawnPolicy(background="always"),
        )
        bare = await tools["read_subagent"].ainvoke(
            {"handle": h}, config={"configurable": {"thread_id": "w1"}})
        waited = await tools["read_subagent"].ainvoke(
            {"handle": h, "wait_s": 5}, config={"configurable": {"thread_id": "w1"}})
        orch.close_subagent_bg("w1")
        return bare, waited

    bare, waited = asyncio.run(go())
    assert "running" in bare and "wait_s" in bare
    assert "waited-result" in waited


def test_inline_spawn_returns_result_and_deregisters(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("inline-result"))
    tools = _sub_tools(SpawnPolicy(allowed_children=["scout"]))

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}},
            "s1",
        )
        return _text(out), orch.list_background_subagents("s1")

    text, leftover = asyncio.run(go())
    assert "inline-result" in text
    assert leftover == []


def test_always_detaches_regardless_of_param(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run())
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="always")
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}, "background": False},
            "s2",
        )
        orch.close_subagent_bg("s2")
        return _text(out)

    assert "in the background as" in asyncio.run(go())


def test_headless_never_detaches(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("headless-result"))
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="always")
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}, "background": True},
            "s3", interactive=False,
        )
        return _text(out)

    assert "headless-result" in asyncio.run(go())
    assert orch.list_background_subagents("s3") == []


def test_inline_spawn_escalates_on_timeout(monkeypatch):
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(2)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="late"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="auto", timeout_s=0.2)
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}},
            "s4",
        )
        text = _text(out)
        handle = text.split("'")[1]
        killed = await _call(tools["kill_subagent"], {"handle": handle}, "s4")
        return text, _text(killed)

    text, killed = asyncio.run(go())
    assert "still running" in text
    assert "Killed" in killed


def test_kill_subagent_stops_a_blocking_child(monkeypatch):
    """The motivating case: a child spawned with background=False is stoppable.
    Impossible before this change, because a blocking spawn had no handle."""
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(30)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)
    tools = _sub_tools(
        SpawnPolicy(allowed_children=["scout"], background="auto", timeout_s=0.2)
    )

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}, "background": False},
            "s5",
        )
        handle = _text(out).split("'")[1]
        assert orch.get_background_subagent("s5", handle) is not None
        killed = await _call(tools["kill_subagent"], {"handle": handle}, "s5")
        return _text(killed), orch.get_background_subagent("s5", handle)

    killed, gone = asyncio.run(go())
    assert "Killed" in killed
    assert gone is None


def test_dispatch_detaches_interactively_and_blocks_headless(monkeypatch):
    monkeypatch.setattr(orch, "run_subagent", _fake_run("fan"))
    policy = SpawnPolicy(
        allowed_children=["scout"], enable_parallel=True,
        max_parallel=2, max_background=4,
    )
    tools = _sub_tools(policy)
    tasks = [{"agent_id": "scout", "task": f"t{i}"} for i in range(3)]

    async def go():
        detached = await _call(
            tools["dispatch_subagents"], {"tasks": tasks, "state": {}}, "d1"
        )
        blocking = await _call(
            tools["dispatch_subagents"], {"tasks": tasks, "state": {}}, "d2",
            interactive=False,
        )
        orch.close_subagent_bg("d1")
        return _text(detached), _text(blocking)

    detached, blocking = asyncio.run(go())
    assert "sub_1" in detached and "sub_3" in detached
    assert detached.count("sub_") >= 3
    assert "fan" in blocking


def test_dispatch_pads_each_child_state_for_the_spawn_cap(monkeypatch):
    """Review finding 1: every child in an interactive fan-out used to see the
    same unmodified parent state, so run_subagent's max_spawns_per_thread check
    (len(state['subagent_runs'])) never tripped for a batch. Each child must now
    see the same per-index __pending_j padding run_subagents already uses."""
    seen_lengths: list[int] = []

    async def fake_run(agent_id, task, *, state, config, spawn_ctx, policy):
        seen_lengths.append(len(state.get("subagent_runs", []) or []))
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", fake_run)
    policy = SpawnPolicy(
        allowed_children=["scout"], enable_parallel=True,
        max_parallel=3, max_background=4,
    )
    tools = _sub_tools(policy)
    tasks = [{"agent_id": "scout", "task": f"t{i}"} for i in range(3)]

    async def go():
        await _call(tools["dispatch_subagents"], {"tasks": tasks, "state": {}}, "pad1")
        await asyncio.sleep(0.05)  # let the fire-and-forget bodies run
        orch.close_subagent_bg("pad1")

    asyncio.run(go())
    assert sorted(seen_lengths) == [0, 1, 2], "children must see increasing padded lengths"


def test_dispatch_refuses_whole_batch_over_max_background(monkeypatch):
    """Review finding 2: dispatch_subagents used to register a whole batch with
    no max_background check, so a fan-out landing on top of existing detached
    spawns could exceed the cap. It must now refuse the WHOLE batch instead."""
    monkeypatch.setattr(orch, "run_subagent", _fake_run("x"))
    policy = SpawnPolicy(
        allowed_children=["scout"], enable_parallel=True,
        max_parallel=2, max_background=2,
    )
    tools = _sub_tools(policy)

    async def go():
        # Fill the cap with 2 already-running detached children.
        for _ in range(2):
            orch.start_background_subagent(
                "scout", "t", state={}, config={"configurable": {"thread_id": "cap-d"}},
                spawn_ctx=None, policy=policy, detached=True,
            )
        tasks = [{"agent_id": "scout", "task": "t"}]
        out = await _call(
            tools["dispatch_subagents"], {"tasks": tasks, "state": {}}, "cap-d"
        )
        before = orch.list_background_subagents("cap-d")
        orch.close_subagent_bg("cap-d")
        return _text(out), before

    text, before = asyncio.run(go())
    assert "background cap reached" in text
    assert len(before) == 2, "a refused batch must not register anything"


def test_inline_spawn_cancellation_does_not_strand_registry_entry(monkeypatch):
    """REQUIRED beyond the brief: if the caller's turn is cancelled while
    spawn_subagent is awaiting bg.wait() inline, the registry entry must be
    reclaimed rather than stranded forever with detached=False."""
    async def slow(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(30)
        return SubagentRunResult(
            run_id="r", agent_id=agent_id, status="completed", summary="x"
        )

    monkeypatch.setattr(orch, "run_subagent", slow)
    tools = _sub_tools(SpawnPolicy(allowed_children=["scout"]))

    async def go():
        task = asyncio.ensure_future(_call(
            tools["spawn_subagent"],
            {"agent_id": "scout", "task": "t", "state": {}},
            "s6",
        ))
        await asyncio.sleep(0.05)  # let it register + start the inline await
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return orch.list_background_subagents("s6")

    leftover = asyncio.run(go())
    assert leftover == [], "a cancelled inline await must not strand a registry entry"


def test_repeated_interactive_dispatch_batches_hit_max_spawns_per_thread(monkeypatch):
    """Review finding: dispatch_subagents' interactive path never wrote back
    into state["subagent_runs"], so run_subagent's own max_spawns_per_thread
    check (len(state["subagent_runs"])) always saw zero used, letting a model
    dispatch batches indefinitely. count_thread_spawns (backed by _SUB_SEQ,
    which every registered child bumps regardless of detach) must now bound
    total spawns across repeated batches."""
    monkeypatch.setattr(orch, "run_subagent", _fake_run("x"))
    policy = SpawnPolicy(
        allowed_children=["scout"], enable_parallel=True,
        max_parallel=3, max_background=100, max_spawns_per_thread=6,
    )
    tools = _sub_tools(policy)
    tasks = [{"agent_id": "scout", "task": f"t{i}"} for i in range(3)]

    async def go():
        texts = []
        for _ in range(3):  # 3 batches of 3 = 9, budget is 6: must refuse by batch 3
            out = await _call(
                tools["dispatch_subagents"], {"tasks": tasks, "state": {}}, "budget-d"
            )
            texts.append(_text(out))
        orch.close_subagent_bg("budget-d")
        return texts

    texts = asyncio.run(go())
    assert "sub_" in texts[0] and "sub_" in texts[1], "first two batches fit the budget"
    assert "spawn budget reached" in texts[2]
    assert "max_spawns_per_thread" in texts[2]


def test_spawn_subagent_detach_refused_over_max_spawns_per_thread(monkeypatch):
    """Same fix, the single-spawn path: an explicit detached spawn_subagent
    call must also be bounded by max_spawns_per_thread once other detached
    spawns have already used the budget up."""
    monkeypatch.setattr(orch, "run_subagent", _fake_run("x"))
    policy = SpawnPolicy(
        allowed_children=["scout"], background="always",
        max_background=100, max_spawns_per_thread=1,
    )
    tools = _sub_tools(policy)

    async def go():
        first = await _call(
            tools["spawn_subagent"], {"agent_id": "scout", "task": "t", "state": {}},
            "budget-s",
        )
        second = await _call(
            tools["spawn_subagent"], {"agent_id": "scout", "task": "t", "state": {}},
            "budget-s",
        )
        orch.close_subagent_bg("budget-s")
        return _text(first), _text(second)

    first, second = asyncio.run(go())
    assert "in the background as" in first
    assert "spawn budget reached" in second
    assert "max_spawns_per_thread" in second


class _ForcedLibrary:
    """Minimal subagent library: one profile that asks to always run detached."""

    def profile(self, agent_id):
        import types

        return types.SimpleNamespace(agent_id=agent_id, force_background=True)

    def profiles(self, include_disabled=False):
        return []


@pytest.mark.parametrize("mode, detaches", [("auto", True), ("never", False)])
def test_force_background_profile_detaches_unless_never(monkeypatch, mode, detaches):
    import types

    from ziro.subagents.tool import make_subagent_tools

    monkeypatch.setattr(orch, "run_subagent", _fake_run("forced-result"))
    policy = SpawnPolicy(allowed_children=["fd:bg"], background=mode)
    tools = {t.name: t for t in make_subagent_tools(types.SimpleNamespace(subagents=_ForcedLibrary()), policy)}

    async def go():
        out = await _call(
            tools["spawn_subagent"],
            {"agent_id": "fd:bg", "task": "t", "state": {}, "background": False},
            "forced-" + mode,
        )
        orch.close_subagent_bg("forced-" + mode)
        return _text(out)

    text = asyncio.run(go())
    assert ("Started subagent" in text and "in the background" in text) is detaches
    assert ("forced-result" in text) is (not detaches)
