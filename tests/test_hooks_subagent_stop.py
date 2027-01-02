import asyncio
import sys

from ziro.core.agent_models import ToolPolicy
from ziro.hooks.models import HookDecision, HookEvent
from ziro.tools.registry import ToolRegistry


def test_spawn_context_has_runner_field():
    from ziro.subagents.orchestrator import SpawnContext
    import dataclasses

    fields = {f.name for f in dataclasses.fields(SpawnContext)}
    assert "runner" in fields  # F30: optional HookRunner slot


def test_subagent_stop_fires_via_runner(monkeypatch):
    """A runner given a subagent_stop hook fires it with the expected payload."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec, HookContext

    seen = []

    def note(ctx):
        seen.append((ctx.event.value, ctx.tool_name, (ctx.tool_result or {}).get("status")))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_substop", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="ss", event=HookEvent.subagent_stop, python=f"{__name__}:_note_substop"),
    ])))
    runner.run(HookEvent.subagent_stop, HookContext(
        event=HookEvent.subagent_stop, state={}, config={"agent_id": "p"},
        tool_name="scout", tool_result={"run_id": "r1", "status": "completed"},
    ))
    assert seen == [("subagent_stop", "scout", "completed")]


class _FakeChildGraph:
    """Stands in for the compiled child graph — returns a canned reply without
    touching an LLM, so ``run_subagent`` runs its real body through to the
    ``status="completed"`` return (and therefore the fire-site)."""

    async def ainvoke(self, state, config, **_kw):
        from langchain_core.messages import AIMessage

        return {"messages": [AIMessage(content="done")]}


def test_run_subagent_fires_subagent_stop_with_real_payload(monkeypatch):
    """Review-fix (F30/A4): drives ``run_subagent`` end-to-end — with only the
    heavy child-graph compile/execution stubbed (same seam as
    ``tests/test_subagent_failover.py``) — through to its ``status="completed"``
    return, proving the fire-site's payload construction actually executes:
    ``tool_name=agent_id``, ``tool_result={"run_id":..., "status":"completed"}``,
    and the ``config["configurable"]`` narrowing to user_id/agent_id/thread_id."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import SpawnContext, run_subagent

    seen = []

    def _record(ctx):
        seen.append(ctx)
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_record_substop", _record)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="ss", event=HookEvent.subagent_stop, python=f"{__name__}:_record_substop"),
    ])))

    # Same stubbing seam as test_subagent_failover.py::_wire — bypass the real
    # child-graph compile/LLM/permission-fingerprint machinery, keep everything
    # else (gating, run_id construction, the hook fire-site) real.
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", lambda *a, **k: _FakeChildGraph())
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.get_subagent_profile",
        lambda aid: type("P", (), {"skills": [], "model": None, "reasoning_effort": None, "load_tool_policy": lambda self: ToolPolicy()})(),
    )
    monkeypatch.setattr("ziro.subagents.orchestrator._persist_transcript", lambda *a, **k: None)
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/ok"], None),
    )

    ctx = SpawnContext(
        llm=None, store=object(), checkpointer=None, registry=ToolRegistry(),
        parent_core=[], runner=runner,
    )
    cfg = {"configurable": {
        "thread_id": "t1", "provider": "openrouter", "user_id": "u1", "agent_id": "parent",
    }}

    res = asyncio.run(run_subagent(
        "scout", "do it", state={}, config=cfg, spawn_ctx=ctx, policy=SpawnPolicy(),
    ))

    assert res.status == "completed"
    assert len(seen) == 1
    hctx = seen[0]
    assert hctx.event == HookEvent.subagent_stop
    assert hctx.tool_name == "scout"
    assert hctx.tool_result["status"] == "completed"
    assert hctx.tool_result.get("run_id")
    assert hctx.config == {"user_id": "u1", "agent_id": "parent", "thread_id": "t1"}


def _stub_child(monkeypatch):
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", lambda *a, **k: _FakeChildGraph())
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.get_subagent_profile",
        lambda aid: type("P", (), {"skills": [], "model": None, "reasoning_effort": None, "load_tool_policy": lambda self: ToolPolicy()})(),
    )
    monkeypatch.setattr("ziro.subagents.orchestrator._persist_transcript", lambda *a, **k: None)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_subagent_run_config", lambda *a, **k: (["m/ok"], None))


def _run_subagent(runner, cfg):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import SpawnContext, run_subagent

    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=ToolRegistry(),
                       parent_core=[], runner=runner)
    return run_subagent("scout", "do it", state={}, config=cfg, spawn_ctx=ctx, policy=SpawnPolicy())


def test_slow_subagent_stop_hook_does_not_block_the_loop(monkeypatch):
    """The stop hook runs via ``arun`` (a worker thread), so a slow plugin hook cannot freeze the session loop."""
    import time

    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec

    def slow(ctx):
        time.sleep(0.5)
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_slow_substop", slow)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="ss", event=HookEvent.subagent_stop, python=f"{__name__}:_slow_substop"),
    ])))
    _stub_child(monkeypatch)
    ticks = []

    async def main():
        async def ticker():
            while True:
                ticks.append(1)
                await asyncio.sleep(0.02)

        t = asyncio.create_task(ticker())
        res = await _run_subagent(runner, {"configurable": {"thread_id": "t1", "agent_id": "parent"}})
        t.cancel()
        return res

    assert asyncio.run(main()).status == "completed"
    assert len(ticks) > 10  # a blocked loop would tick once or twice during the 0.5 s hook


def test_subagent_stop_reaches_agent_events_observers(monkeypatch):
    import time

    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.events import EventChannel
    from ziro.hooks.models import HooksConfig

    ch, got = EventChannel(), []
    ch.subscribe(lambda ev: ev.event is HookEvent.subagent_stop and got.append((ev.event, ev.tool_name)))
    _stub_child(monkeypatch)
    runner = HookRunner(HookRegistry.from_config(HooksConfig()))
    asyncio.run(_run_subagent(runner, {"configurable": {"thread_id": "t1", "event_channel": ch}}))
    end = time.monotonic() + 2
    while not got and time.monotonic() < end:
        time.sleep(0.01)
    assert got == [(HookEvent.subagent_stop, "scout")]
