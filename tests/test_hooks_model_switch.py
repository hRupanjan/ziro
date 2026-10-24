# tests/test_hooks_model_switch.py
import types

import pytest

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []


def _rec(ctx):
    seen.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context="switched note") if ctx.event is HookEvent.post_model_switch else HookDecision()


def _deny(ctx):
    return HookDecision(verb="deny", reason="budget")


def _ask(ctx):
    return HookDecision(verb="interrupt", reason="sure?", payload={"hitl": True})


def _stub(fn):
    from ziro.runtime.runner import TurnRunner

    r = object.__new__(TurnRunner)
    r.thread_id, r.active_model, r.active_provider, r._config = "t1", "m/a", "openrouter", {"configurable": {"thread_id": "t1"}}
    r._hook_runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="p", event=HookEvent.pre_model_switch, python=f"{__name__}:{fn}"),
        HookSpec(name="q", event=HookEvent.post_model_switch, python=f"{__name__}:_rec")])))
    applied = []

    def _rebuild():
        applied.append(r.model_override)
        r.active_model = r.model_override

    r._persist_thread_llm, r._rebuild_graph = (lambda: None), _rebuild

    async def _msgs():
        return []

    r.get_state_messages = _msgs
    return r, applied


async def test_user_switch_fires_pre_and_post_and_queues_context():
    from ziro.hooks.registry import pop_pending_context

    seen.clear()
    r, applied = _stub("_rec")
    await r.switch_model("m/b[1m]", source="command")
    assert applied == ["m/b[1m]"]
    assert [e for e, _ in seen] == ["pre_model_switch", "post_model_switch"]
    assert seen[0][1]["from_model"] == "m/a" and seen[0][1]["source"] == "command" and seen[0][1]["cache_ttl"] == "5m"
    assert pop_pending_context("t1") == "switched note"


async def test_deny_refuses_and_internal_switch_fires_nothing():
    from ziro.runtime.runner import ModelSwitchRefused

    seen.clear()
    r, applied = _stub("_deny")
    with pytest.raises(ModelSwitchRefused, match="budget"):
        await r.switch_model("m/b", source="picker")
    assert applied == []
    await r.switch_model("m/c")
    assert applied == ["m/c"] and seen == []


async def test_ask_uses_approve():
    from ziro.graph.interrupts import InterruptResponse
    from ziro.runtime.runner import ModelSwitchRefused

    r, applied = _stub("_ask")

    async def no(req):
        return InterruptResponse(action="deny", source="human")

    async def yes(req):
        return InterruptResponse(action="allow", source="human")

    with pytest.raises(ModelSwitchRefused):
        await r.switch_model("m/b", source="command", approve=no)
    await r.switch_model("m/b", source="command", approve=yes)
    assert applied == ["m/b"]


async def test_deny_reason_is_sanitized_and_capped():
    from ziro.runtime.runner import ModelSwitchRefused

    globals()["_long_deny"] = lambda ctx: HookDecision(verb="deny", reason="\x1b[31mred‮" + "x" * 5000)
    r, applied = _stub("_long_deny")
    with pytest.raises(ModelSwitchRefused) as exc:
        await r.switch_model("m/b", source="command")
    text = str(exc.value)
    assert "\x1b" not in text and "‮" not in text and len(text) <= 300 and applied == []


async def test_interrupt_without_hitl_marker_does_not_block():
    globals()["_soft"] = lambda ctx: HookDecision(verb="interrupt", reason="hmm")
    r, applied = _stub("_soft")
    await r.switch_model("m/b", source="picker")
    assert applied == ["m/b"]


async def test_ask_without_approve_is_refused():
    from ziro.runtime.runner import ModelSwitchRefused

    r, applied = _stub("_ask")
    with pytest.raises(ModelSwitchRefused):
        await r.switch_model("m/b", source="command")
    assert applied == []


async def test_context_tokens_come_from_the_last_ai_message():
    from langchain_core.messages import AIMessage, HumanMessage

    seen.clear()
    r, _ = _stub("_rec")

    async def _msgs():
        return [AIMessage("a", usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}),
                HumanMessage("q"),
                AIMessage("b", usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10})]

    r.get_state_messages = _msgs
    await r.switch_model("m/b", source="command")
    assert seen[0][1]["context_tokens"] == 10 and seen[0][1]["requested_model"] == "m/b"


async def test_per_turn_override_fires_no_switch_event():
    seen.clear()
    r, _ = _stub("_rec")
    r.provider_override, r.model_override, r.reasoning_effort = None, None, None
    async with r._turn_overrides({"model": "m/other", "effort": "low"}):
        pass
    assert seen == []


async def _until_queued(pop, thread_id: str) -> str:
    """The text a hook queued for the thread. The hook runs on a worker and queues its text after it returned,
    so the text is awaited, not guessed with a pause; the bound only matters on a failure."""
    import asyncio

    for _ in range(1500):
        text = pop(thread_id)
        if text:
            return text
        await asyncio.sleep(0.02)
    return ""


async def test_resume_switch_queues_context_for_the_thread():
    import asyncio

    from ziro.hooks.model_switch import fire_resume_switch, model_switch_data
    from ziro.hooks.registry import pop_pending_context

    seen.clear()
    r, _ = _stub("_rec")
    fire_resume_switch(r._hook_runner, r._config, "t9", model_switch_data("m/a", "m/b", "m/b", "resume", []))
    queued = await _until_queued(pop_pending_context, "t9")
    assert seen[0][1]["source"] == "resume" and queued == "switched note"


async def test_repl_session_refusal_leaves_model_unchanged():
    from tests.test_commands import make_session
    from ziro.runtime.runner import ModelSwitchRefused

    s = make_session()
    s._hook_runner = _stub("_deny")[0]._hook_runner
    with pytest.raises(ModelSwitchRefused, match="budget"):
        await s.rebuild_for_model("m/b", source="command")
    assert s.active_model == "some/model"


async def test_switch_thread_fires_resume_only_when_the_pair_changed(monkeypatch):
    import asyncio
    import types

    from ziro.hooks.registry import pop_pending_context
    from ziro.runtime import runner as runner_mod

    seen.clear()
    r, _ = _stub("_rec")
    r.fs_cfg = types.SimpleNamespace(clear_on_resume=False)
    r._registry = None  # no graph to rebind: only the hook wiring is under test
    r.provider_override = r.model_override = None
    for name in ("_close_bash_session", "_refresh_mode"):
        setattr(r, name, lambda: None)
    r._build_config = lambda: {"configurable": {"thread_id": r.thread_id}}
    r._resolve_provider_model = lambda: ("openrouter", "m/b")
    monkeypatch.setattr(runner_mod, "_maybe_clear_scratch_on_resume", lambda *a, **k: None)
    monkeypatch.setattr(runner_mod, "resolve_workspace_root", lambda: None)
    monkeypatch.setattr("ziro.state.threads_index.thread_llm", lambda t: (None, None))
    r.switch_thread("t2")
    queued = await _until_queued(pop_pending_context, "t2")
    assert [(e, d["source"], d["from_model"], d["to_model"]) for e, d in seen] == [
        ("post_model_switch", "resume", "m/a", "m/b")]
    assert queued == "switched note"
    seen.clear()
    r.switch_thread("t3")  # same pair now: nothing to announce
    await asyncio.sleep(0.2)
    assert seen == []


async def test_repl_model_command_prints_a_hostile_reason_literally():
    import io

    from rich.console import Console

    from tests.test_commands import make_session
    from ziro.runtime.runner import ModelSwitchRefused
    from ziro_cli.commands.builtins import _model

    s = make_session()

    async def refuse(*a, **k):
        raise ModelSwitchRefused("no [/nope] [link=https://evil.example]x[/link]")

    s.rebuild_for_model = refuse  # type: ignore[method-assign]
    out = io.StringIO()
    _model(s, "m/b", Console(file=out, force_terminal=False, width=200))
    await s.pending_coro
    assert "no [/nope] [link=https://evil.example]x[/link]" in out.getvalue()
